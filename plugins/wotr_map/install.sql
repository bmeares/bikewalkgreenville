-- Run as the sql:bwg application role. Keep team pipes private and publish
-- only rendered tiles, road names, selected lines and public contact fields.
-- No new role grants, elevated privileges, or dependencies blocking ETL drops.
BEGIN;
CREATE SCHEMA IF NOT EXISTS wotr_map;
REVOKE ALL ON SCHEMA wotr_map FROM PUBLIC;

CREATE OR REPLACE FUNCTION wotr_map.road_tile(z integer, x integer, y integer)
RETURNS bytea
LANGUAGE sql STABLE STRICT SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $body$
-- Keep the GiST lookup in state plane feet. The query margin must cover
-- ST_AsMVTGeom's 64-unit buffer, including lines just across tile seams.
WITH tile AS (
    SELECT ST_TileEnvelope(z, x, y) AS box,
           ST_Transform(ST_TileEnvelope(z, x, y, margin => 64.0 / 4096), 6570) AS search_box
), features AS (
    SELECT r."Facility ID" AS id,
           CASE r."Type"
               WHEN 'Municipal Road' THEN 'Municipal'
               WHEN 'County Road' THEN 'County'
               WHEN 'Private' THEN 'Private'
               ELSE 'State'
           END AS kind,
           ST_AsMVTGeom(
               ST_Simplify(ST_Transform(r.geometry, 3857), (ST_XMax(tile.box) - ST_XMin(tile.box)) / 1024, true),
               tile.box, 4096, 64
           ) AS geom
    FROM "Roads".roads_clip r CROSS JOIN tile
    WHERE r.geometry && tile.search_box
      AND (r."Type" IN ('Interstate Highway', 'US Highway', 'State Road')
           OR (z >= 11 AND r."Type" IN ('Municipal Road', 'County Road', 'Private')))
)
SELECT ST_AsMVT(features, 'roads', 4096, 'geom') AS tile FROM features;
$body$;

CREATE OR REPLACE FUNCTION wotr_map.boundary_tile(z integer, x integer, y integer)
RETURNS bytea
LANGUAGE sql STABLE STRICT SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $body$
WITH tile AS (
    SELECT ST_TileEnvelope(z, x, y) AS box,
           ST_Transform(ST_TileEnvelope(z, x, y, margin => 64.0 / 4096), 6570) AS search_box
), areas AS (
    SELECT "Municipality Name" AS name, geometry
    FROM "Boundaries".boundaries
    WHERE "Municipality Name" NOT IN ('Greer', 'Fountain Inn')
    UNION ALL
    SELECT 'Greer', geometry FROM "Boundaries"."boundaries_greer-clipped"
    UNION ALL
    SELECT 'Fountain Inn', geometry FROM "Boundaries"."boundaries_fountain-inn-clipped"
    UNION ALL
    SELECT 'Greenville County', geometry FROM "Boundaries".boundaries_greenville_county
), features AS (
    SELECT name, ST_AsMVTGeom(ST_Transform(geometry, 3857), tile.box, 4096, 64) AS geom
    FROM areas CROSS JOIN tile
    WHERE geometry && tile.search_box
)
SELECT ST_AsMVT(features, 'boundaries', 4096, 'geom') AS tile FROM features;
$body$;

CREATE OR REPLACE FUNCTION wotr_map.contact(facility_id text)
RETURNS TABLE (name text, type text, owner text, phone text, email text, url text, district text)
LANGUAGE sql STABLE STRICT SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $body$
-- Match the tapped segment exactly, even at intersections and on roads
-- maintained by multiple agencies. Only expose the public contact fields.
SELECT r."Name" AS name, r."Type" AS type, r."Owner" AS owner,
       r."Phone" AS phone, r."Email" AS email, r."Online Form" AS url,
       CASE WHEN r."Type" = 'County Road' THEN (
           SELECT string_agg(district_num::text, ', ' ORDER BY district_num)
           FROM "Boundaries".county_council_districts d
           WHERE ST_Intersects(d.geometry, r.geometry)
       ) END AS district
FROM "Roads".roads_clip r
WHERE r."Facility ID" = facility_id
LIMIT 1;
$body$;

-- Rust caches this small dictionary. No geometry travels with suggestions.
CREATE OR REPLACE FUNCTION wotr_map.road_names()
RETURNS text
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $body$
-- Group first so TimescaleDB can read the name index once instead of
-- seeking once per distinct name with SkipScan. Rust ranks the results.
SELECT json_agg("Name")::text
FROM (
    SELECT "Name"
    FROM "Roads".roads_clip
    WHERE "Name" IS NOT NULL AND "Name" <> ''
    GROUP BY "Name"
    UNION
    SELECT "Name" FROM "Roads".srt_roads
    UNION
    SELECT 'Swamp Rabbit Trail' WHERE EXISTS (SELECT FROM "Roads".srt_roads)
) AS names;
$body$;

-- Keep ordinary lookups indexed. Read trail lines from the small, unclipped
-- source so both the overview and named lines include the Laurens County end.
CREATE OR REPLACE FUNCTION wotr_map.ownership(road_name text)
RETURNS text
LANGUAGE sql STABLE STRICT SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $body$
WITH matches AS (
    SELECT "Name", "Owner", "Phone", "Email", "Online Form", "Type", geometry
    FROM "Roads".roads_clip
    WHERE "Name" = road_name AND "Facility ID" NOT LIKE 'SRT-%'
    UNION ALL
    SELECT "Name", "Owner", "Phone", "Email", "Online Form", "Type", geometry
    FROM "Roads".srt_roads
    WHERE road_name = 'Swamp Rabbit Trail' OR "Name" = road_name
), sections AS (
    SELECT r."Name" AS name, r."Owner" AS owner, r."Phone" AS phone,
           r."Email" AS email, r."Online Form" AS url,
           CASE r."Type"
               WHEN 'Municipal Road' THEN 'Municipal'
               WHEN 'County Road' THEN 'County'
               WHEN 'Private' THEN 'Private'
               ELSE 'State'
           END AS kind,
           string_agg(DISTINCT r."Type", ' / ' ORDER BY r."Type") AS type,
           ST_CollectionExtract(ST_Collect(r.geometry), 2) AS lines
    FROM matches r
    WHERE NOT ST_IsEmpty(r.geometry)
    GROUP BY name, owner, phone, email, url, kind
), contacts AS (
    SELECT name, owner, phone, email, url, kind, type,
           CASE WHEN kind = 'County' THEN (
               SELECT string_agg(district_num::text, ', ' ORDER BY district_num)
               FROM "Boundaries".county_council_districts d
               WHERE ST_Intersects(d.geometry, lines)
           ) END AS district,
           ST_AsGeoJSON(ST_Transform(ST_Simplify(lines, 2, true), 4326), 6)::json AS geometry
    FROM sections WHERE NOT ST_IsEmpty(lines)
)
SELECT coalesce(json_agg(contacts ORDER BY name, owner, kind), '[]'::json)::text FROM contacts;
$body$;

REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA wotr_map FROM PUBLIC;
COMMIT;
