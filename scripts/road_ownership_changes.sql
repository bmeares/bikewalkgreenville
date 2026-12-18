-- Compare consecutive county GIS versions of the same road segment.
-- Last Edited is the source edit date, not the legal date of a transfer.
-- Undated trail records cannot be ordered. Private roads have no named owner.
WITH versions AS (
    SELECT "Facility ID" AS facility_id,
           "Name" AS road_name,
           lag("Last Edited") OVER segment AS previous_edit,
           "Last Edited" AS gis_edit,
           lag("Type") OVER segment AS previous_type,
           "Type" AS new_type,
           lag("Owner") OVER segment AS previous_owner,
           "Owner" AS new_owner
    FROM "Roads".roads_deltas
    WHERE "Last Edited" IS NOT NULL AND "Facility ID" IS NOT NULL
    WINDOW segment AS (PARTITION BY "Facility ID" ORDER BY "Last Edited")
)
SELECT *
FROM versions
WHERE previous_edit IS NOT NULL
  AND previous_owner IS DISTINCT FROM new_owner
ORDER BY gis_edit DESC, road_name, facility_id;
