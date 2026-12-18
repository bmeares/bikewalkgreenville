# Who Owns the Roads? map

[Open the map and road search](https://mrsm.bwgvl.org/wotr). Type at least
three letters or numbers. Select a suggestion or use the arrow keys and
Enter. For roads with several owners, choose a section on the map or its
owner in the list. Use the back button on the card to compare sections.

Search **Swamp Rabbit Trail** or **SRT** and press Enter to see the entire
trail. Select a section on the map or in the list for owner contact details.
Choose **All sections of Swamp Rabbit Trail** to return to the overview.

This native Meerschaum plugin serves MapLibre GL JS 5.24.0 from cdnjs and
the Positron basemap from OpenFreeMap. Five read-only PostGIS functions
supply the same-origin map API. No Felt token or separate tile server is
required. The old `/dash/who-owns-the-roads` page remains available for
existing embeds.
The legend uses the three-color BWG mark. The favicon uses its green B.
The native library embeds the SVG and serves it at `/wotr/favicon.svg`.

## Embed

Use this iframe for the combined map and search.

```html
<iframe
  title="Who Owns the Roads? Greenville County"
  src="https://mrsm.bwgvl.org/wotr?loc=34.80697,-82.33282,12.27z&amp;legend=1&amp;cooperativeGestures=1&amp;geolocation=1&amp;zoomControls=1&amp;scaleBar=1"
  style="width:100%;height:clamp(440px,75vh,760px);border:0"
  allow="geolocation; fullscreen"
  allowfullscreen>
</iframe>
```

The bare URL uses this same view. Cooperative gestures default on in frames
and off on standalone pages. Each switch accepts 0 or 1. A collapsed legend
still shows the color key. Phones start collapsed so the map stays tappable.
Geolocation needs HTTPS or localhost and the embedding page's permission.
The Flutter tools screen links to this map. Keep older links working for
previous releases.

## Data and performance

* `/wotr/roads/{z}/{x}/{y}.mvt` reads `"Roads".roads_clip` on `sql:bwg`.
  PostGIS filters in EPSG:6570 with the existing geometry GiST index, then
  transforms, simplifies with a half-pixel tolerance on a 512-pixel tile, and clips in EPSG:3857.
  The buffer extends 64 units beyond a 4096-unit tile. Only the facility ID
  and road group travel with each feature. State includes US highways and
  interstates. At zooms 9–10 the map shows state roads only. Zooms 11–15
  include county, municipal and private roads. MapLibre enlarges the last
  tile level through zoom 19.
* `/wotr/boundaries/{z}/{x}/{y}.mvt` uses zooms 9–12 and the `Boundaries`
  tables `boundaries`, `boundaries_greer-clipped`, `boundaries_fountain-inn-clipped`
  and `boundaries_greenville_county`. Keeping this source separate lets the
  browser reuse the same polygons while zooming further into a neighborhood.
* `/wotr/road?id=…` looks up the tapped facility by primary key. It returns
  the name, type, owner, phone, email, form URL and, for county roads, the
  intersecting `"Boundaries".county_council_districts` numbers. Null contacts
  and N/A values are omitted from the card. No report is submitted by the map.
* `/wotr/search?q=North%20Main%20Street` returns up to ten names. Rust
  normalizes common abbreviations and punctuation and ranks exact matches
  first. Each process caches the name index for five minutes. Only names
  are sent to the browser during autocomplete.
* `/wotr/owners?name=N%20Main%20St` reads one exact name by index and groups
  its sections by owner, contact and road category. Each result includes
  the public contact fields and simplified GeoJSON for that group. These
  lines remain visible at overview zooms where local road tiles are hidden.
  Trail searches use `"Roads".srt_roads` so named lines and the full trail
  include sections outside Greenville County. The overview returns all
  line and owner combinations in one request, independent of the ten-name
  suggestion limit.
* Only the four data handlers have the host's `sql:read` scope. SQL uses fixed
  tables and bound parameters. Missing roads return 404, empty tiles 204,
  and database errors an uncached 503. Tiles and owner responses support gzip.
  The per-process FIFO holds at most 256 tiles and 32 MiB of payload for
  five minutes. HTTP caches may retain successful data for another five
  minutes. The existing WOTR pipeline supplies updates.

## Map usage

The native map sends nonblocking, same-origin events to the write-only
`POST /wotr/usage` handler in [wotr-usage.py](../wotr-usage.py). The Python
companion uses the Meerschaum SQL connector with bound parameters so the
native data routes remain read-only. Do not register the event table as
a public pipe. The old Dash tool continues to use `"Roads".dash_usage`.

Run this private report from the repository root. The second result
includes user-submitted text. Review it before sharing.

```bash
ssh data@mrsm.bwgvl.org 'docker exec -i mrsm-db-1 psql -X -U mrsm -d meerschaum -v ON_ERROR_STOP=1' < scripts/road_usage.sql
```

- Use `wotr_private.monthly.active_browsers` to estimate participation.
  It counts distinct browser IDs with at least one search, road tap, owner
  selection or contact click in a Greenville calendar month. `browsers`
  also includes passive viewers. A view is one page load. A contact
  click does not establish that a call or report was completed.
- Browser IDs are random and change monthly. Shared devices, private windows,
  storage partitioning between the iframe and standalone page, and repeat
  visits on different devices affect estimates. Views without persistent
  storage appear in `views_without_id` and contribute no browser ID.
  Counts cannot identify individual people or establish residency.
- The map logs submitted queries, including unsuccessful searches, and the
  selected road. Autocomplete requests, map tiles and GPS coordinates do
  not generate usage events. Open **Usage & privacy** beneath the map
  instructions and check **Skip usage tracking** to opt out. The client
  skips WebDriver, Global Privacy Control and Do Not Track. The endpoint
  limits accepted events per IP per minute per worker. These are best-effort
  client events and can be blocked or fabricated.
- Production nginx overwrites `X-Real-IP` with `$remote_addr`. Keep port
  8000 bound to loopback. A missing header leaves the IP null. The daily
  TimescaleDB job clears IPs, queries, road names and agency names older
  than 90 days from `wotr_private.events`. Timestamps, event types, embed
  flags, page IDs and rotating browser IDs remain for counting. This job
  does not change nginx logs, database backups or the legacy search log.

## Review GIS ownership changes

The live map reads the current snapshot. The separate
`"Roads".roads_deltas` table keeps dated versions, including segments that
have since disappeared from the live map. Run the following from the
repository root against the populated database to export changes.

```bash
mkdir -p output
psql -X --csv -v ON_ERROR_STOP=1 -f scripts/road_ownership_changes.sql > output/road_ownership_changes.csv
```

The [report](../../scripts/road_ownership_changes.sql) compares consecutive
GIS edit dates within each facility ID. It includes transitions to and from
private roads, which generally have an empty owner field. It excludes first
observations, undated trail records and edits where the owner stayed the
same. Each row describes one segment. A street may have several segments.

The dates describe county GIS edits. Establishing the legal transfer date
requires separate evidence. Changes between snapshots, multiple edits on
the same date, deletions and replacements with a new facility ID cannot
be reconstructed reliably from this table.

## Build and check

Run from this directory with Rust and Cargo installed. Build on a machine
compatible with the API container to avoid compiling Arrow on the small VPS.

```bash
cargo test --locked
cargo clippy --locked --all-targets -- -D warnings
cargo build --release --locked
```

For local testing, use a development Meerschaum configuration with `sql:bwg`
pointing to a populated PostGIS database. The plugin pins the SDK to 5.2.5
and has also been tested with the Meerschaum 5.2.11 API.
Run both SQL files as the application role.

```bash
psql -X -v ON_ERROR_STOP=1 -f install.sql -f usage.sql
```

On plain Postgres without TimescaleDB, schedule
`CALL wotr_private.redact(0, NULL)` daily for the same retention window.

The map functions run with the invoking role's permissions.
They expose just the rendered tiles and the public contact fields, so the
source pipes can retain their existing team visibility.

The SDK loads the descriptor and library from the same directory. To test
the production layout without loading other plugins, run the following.

```bash
mkdir -p target/test-plugins/wotr_map
cp plugin.toml target/release/libwotr_map.so target/test-plugins/wotr_map/
cp ../wotr-usage.py target/test-plugins/
MRSM_PLUGINS_DIR="$PWD/target/test-plugins" mrsm start api -i sql:bwg --host 127.0.0.1 -p 8224
```

In a second terminal, run `./smoke.sh http://127.0.0.1:8224` and open
`http://127.0.0.1:8224/wotr`. Check road toggles, a county district, a
private road with no contact, and mobile scrolling outside the iframe.

## Production rollout

Build against a compatible runtime and test loading the library in the
container before restarting.
On a newer glibc host, the local math library may require GLIBC_2.44
for `sinh`. Use this command to link against a compatible local image.

```bash
mkdir -p target/api-lib
docker run --rm --entrypoint cat bmeares/meerschaum:5.2.11-full /lib64/libm.so.6 > target/api-lib/libm.so
cargo rustc --release --locked --lib -- -L "native=$PWD/target/api-lib"
```

Stage `install.sql`, `usage.sql` and `wotr-usage.py` alongside a `wotr_map/` directory containing `plugin.toml`
and the built `libwotr_map.so`. The library embeds the HTML, CSS, JS and SVG.
Run the following from the staging directory on the production host.
Apply the SQL on first install and when the functions change. Keep a copy
of the previous SQL for rollback.

```bash
set -e
stage=$(docker exec mrsm-api-1 mktemp -d /meerschaum/.wotr-stage.XXXXXXXX)
docker cp wotr_map "mrsm-api-1:$stage/"
docker cp wotr-usage.py "mrsm-api-1:$stage/"
docker exec -w "$stage/wotr_map" mrsm-api-1 python -c 'import ctypes; print(ctypes.CDLL("./libwotr_map.so").mrsm_plugin_v1)'
docker exec -i mrsm-db-1 psql -X -U mrsm -d meerschaum -v ON_ERROR_STOP=1 < install.sql
docker exec -i mrsm-db-1 psql -X -U mrsm -d meerschaum -v ON_ERROR_STOP=1 < usage.sql
docker exec -w "$stage" mrsm-api-1 sh -ec '
  dest=/meerschaum/plugins/wotr_map
  if test -d "$dest"; then mv "$dest" previous; fi
  usage=/meerschaum/plugins/wotr-usage.py
  if test -f "$usage"; then mv "$usage" previous-usage.py; fi
  mv wotr_map "$dest"
  mv wotr-usage.py /meerschaum/plugins/
'
docker restart -t 40 mrsm-api-1
```

After startup run `./smoke.sh https://mrsm.bwgvl.org` from this checkout.
Verify the search embed separately and test the map inside the actual
website before switching links. For rollback move both new plugins out
of `/meerschaum/plugins`, restore the previous package from `$stage/previous`
and `$stage/previous-usage.py` if present, and restart the API. If a previous release needs different
functions, reapply its SQL. The functions can remain unused after removal.
