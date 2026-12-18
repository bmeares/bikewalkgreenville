//! Public Bike Walk Greenville road ownership map and search.
mod search;
use flate2::{Compression, write::GzEncoder};
use meerschaum_plugin::{
    api::{RouteRequest, RouteResponse, RouteSpec},
    arrow::array::{Array, BinaryArray, LargeBinaryArray},
    prelude::*,
};
use std::{
    collections::VecDeque,
    io::Write,
    sync::Mutex,
    time::{Duration, Instant},
};

#[derive(Default)]
struct Map;

impl Plugin for Map {
    fn manifest(&self) -> Value {
        Manifest::new()
            .api_route(RouteSpec::new("map", "GET", "/wotr").public())
            .api_route(RouteSpec::new("js", "GET", "/wotr/map.js").public())
            .api_route(RouteSpec::new("css", "GET", "/wotr/map.css").public())
            .api_route(RouteSpec::new("favicon", "GET", "/wotr/favicon.svg").public())
            .api_route(
                RouteSpec::new("tile", "GET", "/wotr/{layer}/{z:int}/{x:int}/{y:int}.mvt")
                    .public()
                    .host_scopes(["sql:read"]),
            )
            .api_route(
                RouteSpec::new("road", "GET", "/wotr/road")
                    .public()
                    .host_scopes(["sql:read"]),
            )
            .api_route(
                RouteSpec::new("search", "GET", "/wotr/search")
                    .public()
                    .host_scopes(["sql:read"]),
            )
            .api_route(
                RouteSpec::new("owners", "GET", "/wotr/owners")
                    .public()
                    .host_scopes(["sql:read"]),
            )
            .into()
    }

    fn api_route(&self, req: &RouteRequest) -> Result<RouteResponse> {
        let response = match req.name.as_str() {
            "map" => Ok(RouteResponse::bytes(
                "text/html; charset=utf-8",
                include_bytes!("index.html").as_slice(),
            )),
            "js" => Ok(RouteResponse::bytes(
                "text/javascript; charset=utf-8",
                include_bytes!("map.js").as_slice(),
            )),
            "css" => Ok(RouteResponse::bytes(
                "text/css; charset=utf-8",
                include_bytes!("map.css").as_slice(),
            )),
            "favicon" => Ok(RouteResponse::bytes(
                "image/svg+xml",
                include_bytes!("favicon.svg").as_slice(),
            )
            .header("cache-control", "public, max-age=86400")),
            "tile" => tile(req),
            "search" => search::suggest(req.query_param("q").unwrap_or_default()),
            "owners" => search::owners(req),
            "road" => road(req.query_param("id").unwrap_or_default()),
            _ => Ok(RouteResponse::empty(404)),
        };
        // Never cache a failed read as a blank tile or expose host diagnostics.
        Ok(response.unwrap_or_else(|err| {
            eprintln!("wotr_map {}: {err}", req.name);
            RouteResponse::error(503, "Road data temporarily unavailable.")
                .header("cache-control", "no-store")
                .header("retry-after", "30")
        }))
    }
}

export_plugin!(Map);

fn road(id: &str) -> Result<RouteResponse> {
    if id.trim().is_empty() || id.len() > 256 || id.chars().any(char::is_control) {
        return Ok(RouteResponse::error(400, "Invalid facility ID."));
    }
    let rows = host::read_sql_with(
        "sql:bwg",
        "SELECT * FROM wotr_map.contact(:id)",
        &json!({"id": id}),
    )?;
    Ok(match rows.try_to_rows()?.first() {
        Some(row) => RouteResponse::json(row).header("cache-control", "public, max-age=300"),
        None => RouteResponse::error(404, "Road not found."),
    })
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Layer {
    Roads,
    Boundaries,
}

#[derive(Clone, Copy, PartialEq, Eq)]
struct Tile {
    layer: Layer,
    z: u32,
    x: u32,
    y: u32,
    gzip: bool,
}

impl Tile {
    fn parse(req: &RouteRequest) -> Option<Self> {
        let (layer, max_zoom) = match req.path_param("layer")? {
            "roads" => (Layer::Roads, 15),
            "boundaries" => (Layer::Boundaries, 12),
            _ => return None,
        };
        let z = req.path_param("z")?.parse().ok()?;
        let x = req.path_param("x")?.parse().ok()?;
        let y = req.path_param("y")?.parse().ok()?;
        if !(9..=max_zoom).contains(&z) || x >= 1u32 << z || y >= 1u32 << z {
            return None;
        }
        Some(Self {
            layer,
            z,
            x,
            y,
            gzip: accepts_gzip(req),
        })
    }

    // Avoid running state-plane transforms on arbitrary tiles outside Greenville.
    fn in_region(self) -> bool {
        let n = (1 << self.z) as f64;
        let lon = |x: u32| x as f64 / n * 360.0 - 180.0;
        let lat = |y: u32| {
            ((1.0 - 2.0 * y as f64 / n) * std::f64::consts::PI)
                .sinh()
                .atan()
                .to_degrees()
        };
        lon(self.x) < -82.13
            && lon(self.x + 1) > -82.78
            && lat(self.y) > 34.47
            && lat(self.y + 1) < 35.23
    }

    fn render(self) -> Result<Vec<u8>> {
        let query = match self.layer {
            Layer::Roads => "SELECT wotr_map.road_tile(:z::int, :x::int, :y::int) AS tile",
            Layer::Boundaries => "SELECT wotr_map.boundary_tile(:z::int, :x::int, :y::int) AS tile",
        };
        let params = json!({"z": self.z, "x": self.x, "y": self.y});
        let batch = host::read_sql_with("sql:bwg", query, &params)?.to_record_batch()?;
        let column = batch
            .column_by_name("tile")
            .filter(|c| c.len() == 1 && !c.is_null(0))
            .ok_or_else(|| Error::Message("Missing tile".into()))?;
        let bytes = if let Some(a) = column.as_any().downcast_ref::<BinaryArray>() {
            a.value(0)
        } else if let Some(a) = column.as_any().downcast_ref::<LargeBinaryArray>() {
            a.value(0)
        } else {
            return Err(Error::Message(format!(
                "Unexpected tile type {:?}",
                column.data_type()
            )));
        };
        encode(bytes, self.gzip)
    }
}

fn accepts_gzip(req: &RouteRequest) -> bool {
    req.header("accept-encoding")
        .unwrap_or("")
        .split(',')
        .any(|s| s.trim().eq_ignore_ascii_case("gzip"))
}

fn encode(bytes: &[u8], gzip: bool) -> Result<Vec<u8>> {
    if !gzip || bytes.is_empty() {
        return Ok(bytes.to_vec());
    }
    let mut encoder = GzEncoder::new(Vec::new(), Compression::fast());
    encoder
        .write_all(bytes)
        .and_then(|_| encoder.finish())
        .map_err(|e| Error::Message(e.to_string()))
}

fn compressed_response(req: &RouteRequest, mime: &str, bytes: &[u8]) -> Result<RouteResponse> {
    let gzip = accepts_gzip(req);
    Ok(data_response(mime, encode(bytes, gzip)?, gzip))
}

fn data_response(mime: &str, data: Vec<u8>, gzip: bool) -> RouteResponse {
    let mut response = RouteResponse::bytes(mime, data);
    if gzip {
        response = response.header("content-encoding", "gzip");
    }
    response
        .header("vary", "Accept-Encoding")
        .header("cache-control", "public, max-age=300")
}

// A small per-process FIFO for the popular views. Never hold a lock during SQL.
// Bound both memory and entry count (empty tiles cost no payload bytes).
const MAX_BYTES: usize = 32 * 1024 * 1024;
const MAX_ENTRIES: usize = 256;
const TTL: Duration = Duration::from_secs(300);
static CACHE: Mutex<VecDeque<(Tile, Instant, Vec<u8>)>> = Mutex::new(VecDeque::new());

fn tile(req: &RouteRequest) -> Result<RouteResponse> {
    let Some(key) = Tile::parse(req) else {
        return Ok(RouteResponse::empty(404));
    };
    if !key.in_region() {
        return Ok(RouteResponse::empty(204).header("cache-control", "public, max-age=86400"));
    }
    let hit = CACHE
        .lock()
        .unwrap()
        .iter()
        .find(|(k, t, _)| *k == key && t.elapsed() < TTL)
        .map(|(_, _, data)| data.clone());
    let data = match hit {
        Some(data) => data,
        None => {
            let data = key.render()?;
            if data.len() <= MAX_BYTES {
                let mut cache = CACHE.lock().unwrap();
                let mut size = cache.iter().map(|(_, _, v)| v.len()).sum::<usize>() + data.len();
                while cache.len() >= MAX_ENTRIES || size > MAX_BYTES {
                    let Some((_, _, oldest)) = cache.pop_front() else {
                        break;
                    };
                    size -= oldest.len();
                }
                cache.push_back((key, Instant::now(), data.clone()));
            }
            data
        }
    };
    if data.is_empty() {
        return Ok(RouteResponse::empty(204).header("cache-control", "public, max-age=300"));
    }
    Ok(data_response(
        "application/vnd.mapbox-vector-tile",
        data,
        key.gzip,
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn request(layer: &str, z: &str, x: &str, y: &str) -> RouteRequest {
        RouteRequest {
            name: "tile".into(),
            path_params: [("layer", layer), ("z", z), ("x", x), ("y", y)]
                .map(|(k, v)| (k.to_owned(), v.to_owned()))
                .into(),
            ..Default::default()
        }
    }

    #[test]
    fn greenville_is_in_bounds_across_zoom_levels() {
        for (z, x, y) in [
            ("9", "138", "203"),
            ("12", "1111", "1625"),
            ("15", "8889", "13000"),
        ] {
            assert!(Tile::parse(&request("roads", z, x, y)).unwrap().in_region());
        }
    }

    #[test]
    fn invalid_and_outside_tiles_do_not_query_the_host() {
        for req in [
            request("roads", "8", "0", "0"),
            request("roads", "32", "1", "1"),
            request("roads", "12", "4096", "0"),
            request("roads", "12", "1", "-1"),
            request("buildings", "12", "1111", "1625"),
            request("boundaries", "13", "2222", "3250"),
        ] {
            assert_eq!(Map.api_route(&req).unwrap().status, 404);
        }
        assert_eq!(
            Map.api_route(&request("boundaries", "12", "0", "0"))
                .unwrap()
                .status,
            204
        );
    }

    #[test]
    fn cache_key_separates_layers_and_encodings() {
        let mut req = request("roads", "12", "1111", "1625");
        let plain = Tile::parse(&req).unwrap();
        assert!(plain != Tile::parse(&request("boundaries", "12", "1111", "1625")).unwrap());
        req.headers
            .insert("accept-encoding".into(), vec!["br, gzip, deflate".into()]);
        assert!(Tile::parse(&req).unwrap() != plain);
        req.headers
            .insert("accept-encoding".into(), vec!["gzip;q=0".into()]);
        assert!(Tile::parse(&req).unwrap() == plain);
    }

    #[test]
    fn invalid_facility_ids_are_rejected_before_sql() {
        for id in [" ", "abc\0", &"x".repeat(257)] {
            assert_eq!(road(id).unwrap().status, 400);
        }
    }
}
