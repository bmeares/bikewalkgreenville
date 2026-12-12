"""Recreate the BWG background jobs on prod (mrsm.bwgvl.org).

Run inside the API container:
    docker cp scripts/prod/create_jobs.py mrsm-api-1:/tmp/ && docker exec mrsm-api-1 python /tmp/create_jobs.py [job-name ...]

Existing jobs with the same name are deleted and recreated. Schedules are UTC.
"""
import json
import sys

from meerschaum.jobs import Job

WOTR_SPLITS = (
    "roads_county_road srt roads_interstate_highway roads_interstate_us_state "
    "roads_municipal_road roads_private roads_state_road roads_us_highway"
)


def chain(schedule, jitter, line):
    return ["chain", "-s", schedule, "--jitter", jitter, "-y", "-P",
            json.dumps({"sub_args_line": line, "patch_args": None}, separators=(",", ":"))]


JOBS = {
    "bwg-events-watcher": ["sync", "pipes", "-t", "events", "-i", "sql:bwg", "-s", "hourly", "--jitter", "300s", "-y"],
    "bwg-events": ["sync", "pipes", "-c", "plugin:bwg-events", "-m", "events", "-i", "sql:bwg", "-s", "hourly", "--jitter", "180s", "-y"],
    "bwg-bcycle": ["sync", "pipes", "-c", "plugin:bcycle", "-m", "stations", "-i", "sql:bwg", "-s", "10 1 * * *", "--jitter", "120s", "-y"],
    "bwg-bike-parking": ["sync", "pipes", "-t", "bike-parking", "-i", "sql:bwg", "-s", "25 1 * * *", "--jitter", "120s", "-y", "--nopretty"],
    "bwg-osm-paths": ["sync", "pipes", "-c", "plugin:map-layers", "-m", "osm_paths", "-i", "sql:bwg", "-s", "0 2 * * *", "--jitter", "180s", "-y"],
    "bwg-transit": ["sync", "pipes", "-t", "transit", "-i", "sql:bwg", "-s", "30 2 * * *", "--jitter", "180s", "-y", "--nopretty"],
    "bwg-duke": ["sync", "pipelines", "duke", "-i", "sql:bwg", "-s", "0 3 * * *", "--jitter", "180s", "-y"],
    "bwg-parking": ["sync", "pipelines", "parking", "-i", "sql:bwg", "-s", "every 10 minutes", "--jitter", "60s", "-y"],
    "bwg-who-owns-the-roads": chain(
        "0 4 * * *", "300s",
        "fetch layer 'Street Centerline' -f --min-seconds 120 -i sql:bwg"
        " + drop pipes -c plugin:greenville-county -m Transportation -l TRA_STREETCL -i sql:bwg -y"
        f" + drop pipes -t who-owns-the-roads -m {WOTR_SPLITS} -i sql:bwg -y"
        " + sync pipelines who-owns-the-roads -i sql:bwg",
    ),
    "bwg-trails-output": chain(
        "hourly", "240s",
        "drop pipes -m trails -i sql:trails -y + sync pipelines trails-output -i sql:bwg",
    ),
    "bwg-annex-watch": chain(
        "every 12 hours", "300s",
        "drop pipes -c plugin:greenville-county -m Boundaries -l BND_MUNICIPAL -i sql:bwg -y"
        " + sync pipelines annex-watch -i sql:bwg -w 1"
        " + export geojson -t boundaries -i sql:bwg",
    ),
}

only = set(sys.argv[1:])
for name, sysargs in JOBS.items():
    if only and name not in only:
        continue
    job = Job(name, sysargs, executor_keys="local")
    if job.exists():
        job.delete()
        job = Job(name, sysargs, executor_keys="local")
    print(name, job.start())
