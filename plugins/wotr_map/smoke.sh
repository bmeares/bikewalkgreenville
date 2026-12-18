#!/usr/bin/env bash
# Read-only checks against a running API with the Greenville pipes populated.
set -euo pipefail
root="${1:-http://127.0.0.1:8000}/wotr"
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT

check() {
    local path=$1 expected=$2 actual
    actual=$(curl --compressed --silent --show-error --max-time 20 \
        --output "$dir/body" --dump-header "$dir/headers" --write-out '%{http_code}' "$root$path")
    echo "$actual $root$path"
    [[ "$actual" == "$expected" ]]
}

check '' 200
grep -q '/wotr/map.js' "$dir/body"
grep -q 'rel="icon".*href="/wotr/favicon.svg"' "$dir/body"
grep -q 'id="privacy-link".*aria-controls="privacy"' "$dir/body"
grep -q '<dialog id="privacy"' "$dir/body"
grep -q 'id="opt-out" type="checkbox"' "$dir/body"
check /favicon.svg 200
grep -iq 'content-type: image/svg+xml' "$dir/headers"
grep -q '<svg ' "$dir/body"
check /map.js 200
check /map.css 200
for layer in roads boundaries; do
    check "/$layer/12/1111/1625.mvt" 200
    grep -iq 'content-type: application/vnd.mapbox-vector-tile' "$dir/headers"
    grep -aq "$layer" "$dir/body"
    if [[ $layer == roads ]]; then
        id=$(grep -aoE 'RDINV[0-9]+' "$dir/body" | sed -n '1p')
        check "/road?id=$id" 200
        grep -q '"owner"' "$dir/body"
        grep -q '"type"' "$dir/body"
    fi
done
check /roads/12/0/0.mvt 204
check /roads/12/4096/0.mvt 404
check /road 400
check '/road?id=missing-facility' 404
check '/search?q=ab' 200
grep -q '^\[\]$' "$dir/body"
check '/search?q=East%20North%20Street' 200
grep -q '^\["E North St"' "$dir/body"
check '/search?q=North%20Main%20Street' 200
grep -q '^\["N Main St"' "$dir/body"
for query in Swamp%20Rabbit%20Trail SRT; do
    check "/search?q=$query" 200
    grep -q '^\["Swamp Rabbit Trail"' "$dir/body"
done
check '/owners?name=Swamp%20Rabbit%20Trail' 200
python3 - "$dir/body" <<'PY'
import json, sys
with open(sys.argv[1]) as response:
    sections = json.load(response)
assert len(sections) > 10  # The autocomplete limit must not truncate the overview.
assert all(s["geometry"]["coordinates"] for s in sections)
assert any(s["owner"] == "Laurens County" for s in sections)
assert any(s["name"].startswith("Blue Line | ") for s in sections)
PY
check '/owners?name=Green%20Line%20%7C%20PRISMA%20Health%20Swamp%20Rabbit%20Trail' 200
grep -q 'Laurens County' "$dir/body"
if grep -q 'Blue Line' "$dir/body"; then exit 1; fi
check '/owners?name=N%20Main%20St' 200
grep -q 'City of Greenville' "$dir/body"
grep -q 'SCDOT' "$dir/body"
grep -q 'MultiLineString' "$dir/body"
check /owners 400
check '/owners?name=missing-facility' 404
