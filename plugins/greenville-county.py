#! /usr/bin/env python3
# vim:fenc=utf-8

"""
Parse the Greenville County data and shapefiles.
"""

import os
import time
import pathlib
import shutil
import tempfile
import zipfile
from urllib.parse import urljoin

import meerschaum as mrsm
from meerschaum.utils.warnings import info
from meerschaum.plugins import make_action

__version__ = '0.2.3'

bwg = mrsm.Plugin('bwg')

required = ['geopandas', 'pyogrio', 'pandas[pyarrow]', 'requests']

BASE_URL = "https://www.gcgis.org"
### The county moved its services from `arcgis/.../GreenvilleJS` to `arcgis3/.../GreenvilleNJ`
### (Nov 2026); the old path now answers "Service ... not found".
EXPORT_LAYERS_URL: str = f"{BASE_URL}/arcgis3/rest/services/GreenvilleNJ/ExportLayers/GPServer/ExportLayers"
SUBMIT_JOB_URL: str = f"{EXPORT_LAYERS_URL}/submitJob"
OUTPUT_URL_TEMPLATE: str = f"{EXPORT_LAYERS_URL}/jobs/" + "{job_id}"
LAYER_NAMES: list[str] = [
    'PRISMA Health Swamp Rabbit Trail',
]
DEFAULT_PAGE_SIZE: int = 2000


def fetch(pipe: mrsm.Pipe, **kwargs):
    """
    Parse the `greenville county` shapefiles.
    """
    pd, _, gpd, _ = mrsm.attempt_import(
        'pandas', 'pyarrow', 'geopandas', 'pyogrio',
        venv='greenville-county',
        lazy=False,
    )
    data_path = bwg.module.get_data_path()
    county_path = data_path / 'greenville county'
    metric_path = county_path / pipe.metric_key

    greenville_county_params = pipe.parameters.get('greenville-county', {})
    filetype = greenville_county_params.get('filetype', 'shp')
    layer = greenville_county_params.get('layer', None)
    mapserver_url = greenville_county_params.get('mapserver', None)

    if mapserver_url:
        out_sr = _extract_out_sr(pipe) or greenville_county_params.get('out_sr')
        df = fetch_paginated_mapserver(
            mapserver_url,
            layer=layer,
            layer_id=greenville_county_params.get('layer_id'),
            where=greenville_county_params.get('where', '1=1'),
            page_size=greenville_county_params.get('page_size', DEFAULT_PAGE_SIZE),
            out_sr=out_sr,
        )
        return _validate_dataframe(df, pipe)

    file_path = (
        (metric_path / (pipe.target + '.' + filetype))
        if not layer
        else fetch_layer([layer])
    )
    if not file_path.exists():
        raise FileNotFoundError(f"Path does not exist:\n{file_path}")

    df = gpd.read_file(file_path) if filetype == 'shp' else pd.read_csv(file_path)
    return _validate_dataframe(df, pipe)


def _validate_dataframe(df, pipe: 'mrsm.Pipe'):
    """
    Guard against empty or truncated upstream GIS payloads before syncing
    (especially important for pipes with `fetch: {replace: true}`).
    """
    if df is None or len(df) == 0:
        raise ValueError(f"Fetched 0 rows for {pipe}; refusing to replace existing data.")

    params = pipe.parameters.get('greenville-county', {}) or {}
    min_rows = params.get('min_rows')
    if min_rows is not None and len(df) < int(min_rows):
        raise ValueError(
            f"Fetched only {len(df)} rows for {pipe}, below minimum {int(min_rows)}; "
            "refusing incomplete snapshot."
        )

    required_cols = params.get('required_columns') or []
    missing_cols = [c for c in required_cols if c not in df.columns]
    if missing_cols:
        raise ValueError(
            f"Missing required columns {missing_cols} in fetched data for {pipe}."
        )

    # A large file can still contain bad rows. Check each required field
    # before letting a snapshot replace the currently published roads.
    for col in required_cols:
        if df[col].isna().any():
            raise ValueError(f"Missing values in required column '{col}' for {pipe}.")
    primary_col = (pipe.parameters.get('columns') or {}).get('primary')
    if primary_col and primary_col in required_cols:
        ids = df[primary_col]
        if not ids.is_unique or ids.astype(str).str.strip().eq('').any():
            raise ValueError(f"Expected unique, non-blank '{primary_col}' values for {pipe}.")

    if 'geometry' in required_cols and df['geometry'].is_empty.any():
        raise ValueError(f"Expected non-empty geometries for every row of {pipe}.")

    return df


def _extract_out_sr(pipe: 'mrsm.Pipe') -> int | None:
    """
    Pull the SRID out of a `geometry[..., <srid>]` dtype hint if present.
    """
    import re
    dtypes = pipe.parameters.get('dtypes', {}) or {}
    geom_dtype = dtypes.get('geometry')
    if not geom_dtype or not isinstance(geom_dtype, str):
        return None
    m = re.search(r',\s*(\d+)\s*\]', geom_dtype)
    return int(m.group(1)) if m else None


def fetch_paginated_mapserver(
    mapserver_url: str,
    layer: str | None = None,
    layer_id: int | None = None,
    where: str = '1=1',
    page_size: int = DEFAULT_PAGE_SIZE,
    out_sr: int | None = None,
):
    """
    Query an ArcGIS REST MapServer layer with pagination and return a GeoDataFrame.

    The GP `ExportLayers` service silently truncates results above `MaxExportPublic`
    (1000), so big layers like `Sidewalk` (~18k features) must be paged via the
    underlying MapServer's `query` endpoint.
    """
    requests, gpd, _ = mrsm.attempt_import(
        'requests', 'geopandas', 'pyogrio',
        venv='greenville-county',
        lazy=False,
    )
    mapserver_url = mapserver_url.rstrip('/')

    if layer_id is None:
        if not layer:
            raise ValueError("Must provide `layer` or `layer_id` for paginated fetch.")
        layer_id = resolve_layer_id(mapserver_url, layer)

    layer_url = f"{mapserver_url}/{layer_id}"
    meta_resp = requests.get(f"{layer_url}?f=json", timeout=60)
    meta_resp.raise_for_status()
    layer_meta = meta_resp.json()
    if 'error' in layer_meta:
        raise ValueError(f"ArcGIS metadata error at '{layer_url}': {layer_meta['error']}")
    server_max = layer_meta.get('maxRecordCount') or DEFAULT_PAGE_SIZE
    page_size = min(page_size, server_max)

    if out_sr is None:
        src_sr = layer_meta.get('sourceSpatialReference') or layer_meta.get('extent', {}).get('spatialReference', {})
        out_sr = src_sr.get('latestWkid') or src_sr.get('wkid')

    query_url = f"{layer_url}/query"
    count_http = requests.get(
        query_url,
        params={'where': where, 'returnCountOnly': 'true', 'f': 'json'},
        timeout=60,
    )
    count_http.raise_for_status()
    count_resp = count_http.json()
    if 'error' in count_resp:
        raise ValueError(f"ArcGIS count error at '{query_url}': {count_resp['error']}")
    total = count_resp.get('count', 0)
    if not total:
        raise ValueError(f"ArcGIS layer '{layer_meta.get('name')}' returned 0 features.")
    info(f"Fetching {total} features from '{layer_meta.get('name')}' in pages of {page_size}.")

    frames = []
    offset = 0
    while offset < total:
        params = {
            'where': where,
            'outFields': '*',
            'resultOffset': offset,
            'resultRecordCount': page_size,
            'orderByFields': layer_meta.get('objectIdField') or 'OBJECTID',
            'f': 'geojson',
        }
        if out_sr:
            params['outSR'] = out_sr

        resp = requests.get(query_url, params=params, timeout=120)
        resp.raise_for_status()
        page = resp.json()
        if 'error' in page:
            raise ValueError(f"ArcGIS query error at offset {offset}: {page['error']}")
        features = page.get('features', [])
        if not features:
            break

        gdf = gpd.GeoDataFrame.from_features(features, crs=(f"EPSG:{out_sr}" if out_sr else None))
        frames.append(gdf)
        offset += len(features)
        info(f"Fetched {min(offset, total)}/{total} features.")

        if len(features) < page_size:
            break

    if not frames:
        raise ValueError(f"No features fetched from '{layer_meta.get('name')}' (expected {total}).")

    import pandas as pd
    combined = gpd.GeoDataFrame(
        pd.concat(frames, ignore_index=True),
        crs=frames[0].crs,
    )
    if len(combined) < total:
        raise ValueError(
            f"Incomplete paginated fetch for '{layer_meta.get('name')}': "
            f"got {len(combined)} of {total} features."
        )
    return combined


def resolve_layer_id(mapserver_url: str, layer_name: str) -> int:
    """
    Look up a layer's numeric id by name on a MapServer.
    """
    requests = mrsm.attempt_import('requests', venv='greenville-county', lazy=False)
    resp = requests.get(f"{mapserver_url}?f=json", timeout=60)
    resp.raise_for_status()
    data = resp.json()
    for layer in data.get('layers', []):
        if layer.get('name') == layer_name:
            return layer['id']
    raise ValueError(
        f"Layer '{layer_name}' not found at '{mapserver_url}'. "
        f"Available: {[l.get('name') for l in data.get('layers', [])]}"
    )


def _count_shapefile_features(shp_path: pathlib.Path) -> int:
    """Return the feature count of a shapefile without leaving corrupt exports in place."""
    pyogrio = mrsm.attempt_import('pyogrio', venv='greenville-county', lazy=False)
    info_dict = pyogrio.read_info(shp_path)
    features = info_dict.get('features')
    if features is not None and features >= 0:
        return int(features)
    gpd = mrsm.attempt_import('geopandas', venv='greenville-county', lazy=False)
    return len(gpd.read_file(shp_path))


@make_action
def fetch_layer(
    action: list[str],
    force: bool = False,
    timeout_seconds: int = 300,
) -> pathlib.Path:
    """
    Check the county export in a staging directory before replacing the cache.
    """
    if not action:
        raise ValueError("Provide a layer to fetch.")

    layer = action[0]
    if not layer or layer in ('.', '..') or pathlib.Path(layer).name != layer:
        raise ValueError("Expected one layer name without directory components.")
    data_path = bwg.module.get_data_path()
    gcgis_path = data_path / 'gcgis'
    gcgis_path.mkdir(parents=True, exist_ok=True)
    layer_path = gcgis_path / layer

    if layer_path.exists() and not force:
        return layer_path

    job_id = submit_job(layer)
    job_path = download_job_output(job_id, timeout=timeout_seconds)

    stage_dir = pathlib.Path(tempfile.mkdtemp(dir=gcgis_path, prefix=f".{layer}.stage."))
    backup_dir = stage_dir.with_name(stage_dir.name + ".prev")
    try:
        with zipfile.ZipFile(job_path, 'r') as zip_ref:
            zip_ref.extractall(stage_dir)

        shapefiles = list(stage_dir.glob('*.shp'))
        if not shapefiles:
            raise FileNotFoundError(f"Could not find a shapefile for layer '{layer}'.")

        feature_count = _count_shapefile_features(shapefiles[0])
        if feature_count <= 0:
            raise ValueError(
                f"Exported shapefile for layer '{layer}' contains 0 features; "
                "keeping existing cached layer."
            )
        info(f"Validated staged layer '{layer}' ({feature_count:,} features).")

        had_previous = layer_path.exists()
        if had_previous:
            os.replace(layer_path, backup_dir)
        try:
            os.replace(stage_dir, layer_path)
        except Exception:
            if had_previous and backup_dir.exists() and not layer_path.exists():
                os.replace(backup_dir, layer_path)
            raise
        if backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)
    finally:
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)
        try:
            job_path.unlink(missing_ok=True)
        except OSError:
            pass

    return layer_path
   

def submit_job(layer: str) -> str:
    """
    Create a new job and return its ID.
    """
    requests = mrsm.attempt_import('requests')
    if not layer:
        raise ValueError("No layer defined.")

    response = requests.get(
        SUBMIT_JOB_URL,
        params={
            'f': 'json',
            'maxRec': 100000,
            'formatType': 'Shapefile',
            'layerNames': layer,
            'clip': 'False',
        },
        headers={'Referer': 'https://www.gcgis.org/apps/greenvillejs/'},
        timeout=60,
    )
    response.raise_for_status()
    data = response.json()
    job_id = data.get('jobId')
    if not job_id:
        raise Exception(f"Failed to submit export job for layer '{layer}':\n{data}")
    return job_id
 

def download_job_output(job_id: str, timeout: float | int = 300) -> pathlib.Path:
    """
    Download a job's export file.
    """
    from meerschaum.utils.misc import wget
    data_path = bwg.module.get_data_path()
    gcgis_path = data_path / 'gcgis'
    gcgis_path.mkdir(parents=True, exist_ok=True)
    job_path = gcgis_path / (job_id + '.zip')

    start = time.time()

    while (time.time() - start) < timeout:
        download_url = check_job_output(job_id)
        if download_url is None:
            time.sleep(3)
            info(f"Waiting for job '{job_id}'...")
            continue

        info(f"Downloading job '{job_id}'...")
        wget(download_url, job_path)
        if not job_path.exists():
            raise FileNotFoundError(f"Failed to download job '{job_id}'.")

        info("Downloaded job.")

        return job_path

    raise Exception(f"Job '{job_id}' did not complete within {timeout} seconds.")


def check_job_output(job_id: str) -> str | None:
    """
    If a job has completed, return its output download URL.
    Otherwise return `None`.
    """
    requests = mrsm.attempt_import('requests')
    url = OUTPUT_URL_TEMPLATE.format(job_id=job_id)
    response = requests.get(url, params={'f': 'json'}, timeout=60)
    response.raise_for_status()
    data = response.json()
    job_status = data.get('jobStatus')
    if job_status != 'esriJobSucceeded':
        if job_status in ('esriJobFailed', 'esriJobTimedOut', 'esriJobCancelled', 'esriJobCancelling'):
            raise Exception(f"Job '{job_id}' failed to export (status={job_status}).")
        if not job_status:
            raise Exception(f"Unexpected response for job '{job_id}': {data}")

        return None

    out_zip_path_rel_url = data['results']['OutZipPath']['paramUrl']
    out_zip_url = f"{url}/{out_zip_path_rel_url}"
    response = requests.get(out_zip_url, params={'f': 'json', 'returnType': 'data'}, timeout=60)
    response.raise_for_status()

    data = response.json()
    if not data.get('value'):
        raise Exception(f"Job '{job_id}' returned no download path: {data}")
    ### The new server returns a root-relative path with Windows separators, e.g.
    ### `arcgis3/rest/directories/arcgisjobs/.../ExportLayers_gpserver\\<job>\\scratch/Export_Shapefile.zip`.
    download_rel_url = data['value'].replace('\\', '/')
    download_url = urljoin(BASE_URL + '/', download_rel_url.lstrip('/'))
    return download_url
