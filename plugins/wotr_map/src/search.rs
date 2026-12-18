//! Keep name matching in process so typing doesn't scan PostGIS on every key.
use super::*;
use meerschaum_plugin::serde_json;
use std::sync::Arc;

struct RoadName {
    name: String,
    key: String,
    compact: String,
    lower: String,
}

impl RoadName {
    fn new(name: String) -> Self {
        let key = normalize(&name);
        let compact = key.replace(' ', "");
        Self {
            lower: name.to_ascii_lowercase(),
            name,
            key,
            compact,
        }
    }
}

// Apply the same aliases on both sides. In particular "East North Street"
// and "E North St" must compare equally even though North is a street name.
fn normalize(text: &str) -> String {
    let lower = text.to_ascii_lowercase();
    let words: Vec<_> = lower
        .split(|c: char| !c.is_ascii_alphanumeric())
        .filter(|word| !word.is_empty())
        .collect();
    words
        .iter()
        .map(|&word| match word {
            "north" if words.len() > 1 => "n",
            "south" if words.len() > 1 => "s",
            "east" if words.len() > 1 => "e",
            "west" if words.len() > 1 => "w",
            "northeast" => "ne",
            "northwest" => "nw",
            "southeast" => "se",
            "southwest" => "sw",
            "street" => "st",
            "road" => "rd",
            "avenue" => "ave",
            "boulevard" => "blvd",
            "court" => "ct",
            "drive" => "dr",
            "highway" => "hwy",
            "interstate" => "i",
            "lane" => "ln",
            "circle" => "cir",
            "parkway" => "pkwy",
            "place" => "pl",
            "terrace" => "ter",
            _ => word,
        })
        .collect::<Vec<_>>()
        .join(" ")
}

fn matches<'a>(names: &'a [RoadName], query: &str) -> Vec<&'a str> {
    let normalized = normalize(query);
    let key = match normalized.as_str() {
        "srt" | "prisma health swamp rabbit trail" => "swamp rabbit trail",
        _ => normalized.as_str(),
    };
    let compact = key.replace(' ', "");
    let raw = query.to_ascii_lowercase();
    let mut hits = Vec::new();
    for road in names {
        let rank = if road.lower == raw {
            0
        } else if road.key == key {
            1
        } else if road.key.starts_with(key) || road.lower.starts_with(&raw) {
            2
        } else if road
            .key
            .match_indices(key)
            .any(|(i, _)| road.key[..i].ends_with(' '))
        {
            3
        } else if road.lower.contains(&raw)
            || road.compact.starts_with(&compact)
            || (!key.contains(' ') && road.compact.contains(&compact))
        {
            4
        } else {
            continue;
        };
        hits.push((rank, road.name.len(), road.name.as_str()));
    }
    hits.sort_unstable();
    hits.into_iter().take(10).map(|(_, _, name)| name).collect()
}

fn payload(query: &str, params: Value) -> Result<String> {
    let rows = host::read_sql_with("sql:bwg", query, &params)?.try_to_rows()?;
    rows.into_iter()
        .next()
        .and_then(|mut row| match row["payload"].take() {
            Value::String(s) => Some(s),
            _ => None,
        })
        .ok_or_else(|| Error::Message("Missing search data".into()))
}

struct Index {
    created: Instant,
    names: Arc<Vec<RoadName>>,
}

fn index() -> Result<Arc<Vec<RoadName>>> {
    static INDEX: Mutex<Option<Index>> = Mutex::new(None);
    let mut cache = INDEX.lock().unwrap();
    if let Some(index) = cache.as_ref().filter(|i| i.created.elapsed() < TTL) {
        return Ok(index.names.clone());
    }
    let text = payload("SELECT wotr_map.road_names() AS payload", json!({}))?;
    let names: Vec<String> =
        serde_json::from_str(&text).map_err(|e| Error::Message(e.to_string()))?;
    let names = Arc::new(names.into_iter().map(RoadName::new).collect::<Vec<_>>());
    *cache = Some(Index {
        created: Instant::now(),
        names: names.clone(),
    });
    Ok(names)
}

pub fn suggest(query: &str) -> Result<RouteResponse> {
    let query = query.trim();
    if query.len() > 128 || query.chars().any(char::is_control) {
        return Ok(RouteResponse::error(400, "Invalid search."));
    }
    if query.bytes().filter(u8::is_ascii_alphanumeric).count() < 3 {
        return Ok(RouteResponse::json(&json!([])));
    }
    Ok(RouteResponse::json(&matches(&index()?, query))
        .header("cache-control", "public, max-age=60"))
}

pub fn owners(req: &RouteRequest) -> Result<RouteResponse> {
    let name = req.query_param("name").unwrap_or_default();
    if name.trim().is_empty() || name.len() > 128 || name.chars().any(char::is_control) {
        return Ok(RouteResponse::error(400, "Invalid road name."));
    }
    let data = payload(
        "SELECT wotr_map.ownership(:name) AS payload",
        json!({"name": name}),
    )?;
    if data == "[]" {
        return Ok(RouteResponse::error(404, "Road not found."));
    }
    compressed_response(req, "application/json", data.as_bytes())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn search_aliases_and_ranking() {
        let names = [
            "N Main St",
            "Main St",
            "E North St",
            "Ben St",
            "N I-85",
            "Wade Hampton Blvd",
            "Oneal Rd",
        ]
        .map(|s| RoadName::new(s.into()));
        assert_eq!(matches(&names, "main STREET"), ["Main St", "N Main St"]);
        assert_eq!(matches(&names, "North Main Street"), ["N Main St"]);
        assert_eq!(matches(&names, "east north street"), ["E North St"]);
        assert_eq!(matches(&names, "interstate 85"), ["N I-85"]);
        assert_eq!(matches(&names, "wade ham"), ["Wade Hampton Blvd"]);
        assert_eq!(matches(&names, "O'Neal"), ["Oneal Rd"]);
        assert!(matches(&names, "missing").is_empty());
    }

    #[test]
    fn trail_overview_ranks_above_individual_lines() {
        let line = "Blue Line | PRISMA Health Swamp Rabbit Trail";
        let trail = "Swamp Rabbit Trail";
        let names = [line, trail].map(|s| RoadName::new(s.into()));
        for query in [
            trail,
            "swamp rabbit",
            "SRT",
            "PRISMA Health Swamp Rabbit Trail",
        ] {
            assert_eq!(matches(&names, query), [trail, line]);
        }
        assert_eq!(matches(&names, "blue line"), [line]);
    }

    #[test]
    fn rejects_invalid_or_incomplete_requests_before_sql() {
        assert_eq!(suggest("a%_").unwrap().body, b"[]");
        assert_eq!(suggest(&"x".repeat(129)).unwrap().status, 400);
        assert_eq!(owners(&RouteRequest::default()).unwrap().status, 400);
    }
}
