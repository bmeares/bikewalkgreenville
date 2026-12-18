"""Tests for Who Owns The Roads pipeline guards, compose definitions, and prod job."""
import importlib.util
import json
import pathlib
import sys
import types
import zipfile
from unittest.mock import MagicMock, patch

import geopandas as gpd
import pandas as pd
import pytest
import shapely
import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load_plugin(filename: str, mod_name: str):
    path = REPO_ROOT / 'plugins' / filename
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_pipe(parameters: dict, label: str = "Pipe('test')"):
    p = MagicMock()
    p.parameters = parameters
    p.metric_key = 'Transportation'
    p.target = 'TRA_STREETCL'
    p.__str__ = lambda self: label
    return p


class TestGreenvilleCountyGuards:
    @pytest.fixture(autouse=True)
    def _load(self):
        self.gc = _load_plugin('greenville-county.py', 'greenville_county_test')

    def _valid_gdf(self, n: int = 5) -> gpd.GeoDataFrame:
        return gpd.GeoDataFrame(
            {
                'FACILITYID': [f'ID-{i}' for i in range(n)],
                'FEAT_CODE': [1373] * n,
                'LABEL': [f'Road {i}' for i in range(n)],
                'geometry': [shapely.LineString([(0, i), (10, i)]) for i in range(n)],
            },
            crs='EPSG:6570',
        )

    def test_validate_dataframe_accepts_complete_snapshot(self):
        pipe = _make_pipe({
            'columns': {'primary': 'FACILITYID'},
            'greenville-county': {
                'min_rows': 5,
                'required_columns': ['FACILITYID', 'FEAT_CODE', 'LABEL', 'geometry'],
            },
        })
        gdf = self._valid_gdf(5)
        out = self.gc._validate_dataframe(gdf, pipe)
        assert len(out) == 5

    def test_validate_dataframe_rejects_empty(self):
        pipe = _make_pipe({'columns': {'primary': 'FACILITYID'}})
        empty = gpd.GeoDataFrame(columns=['FACILITYID', 'geometry'], crs='EPSG:6570')
        with pytest.raises(ValueError, match='0 rows'):
            self.gc._validate_dataframe(empty, pipe)

    def test_validate_dataframe_rejects_below_min_rows(self):
        pipe = _make_pipe({
            'columns': {'primary': 'FACILITYID'},
            'greenville-county': {'min_rows': 25000},
        })
        with pytest.raises(ValueError, match='below minimum 25000'):
            self.gc._validate_dataframe(self._valid_gdf(10), pipe)

    def test_validate_dataframe_rejects_missing_required_columns(self):
        pipe = _make_pipe({
            'greenville-county': {'required_columns': ['FACILITYID', 'MISSING_COL']},
        })
        with pytest.raises(ValueError, match='MISSING_COL'):
            self.gc._validate_dataframe(self._valid_gdf(3), pipe)

    def test_validate_dataframe_rejects_empty_geometries(self):
        pipe = _make_pipe({
            'columns': {'primary': 'FACILITYID'},
            'greenville-county': {'min_rows': 3, 'required_columns': ['geometry']},
        })
        gdf = self._valid_gdf(3)
        gdf.loc[0, 'geometry'] = shapely.LineString()
        with pytest.raises(ValueError, match='non-empty geometries'):
            self.gc._validate_dataframe(gdf, pipe)

    @pytest.mark.parametrize('column, value', [
        ('FACILITYID', 'ID-1'), ('FACILITYID', ' '), ('FACILITYID', None),
        ('LABEL', None), ('FEAT_CODE', None), ('geometry', None),
        ('geometry', shapely.LineString()),
    ])
    def test_rejects_bad_rows_even_above_minimum(self, column, value):
        pipe = _make_pipe({
            'columns': {'primary': 'FACILITYID'},
            'greenville-county': {
                'min_rows': 3,
                'required_columns': ['FACILITYID', 'FEAT_CODE', 'LABEL', 'geometry'],
            },
        })
        gdf = self._valid_gdf(5)
        gdf.loc[0, column] = value
        with pytest.raises(ValueError):
            self.gc._validate_dataframe(gdf, pipe)

    def test_layer_name_cannot_escape_cache(self):
        with pytest.raises(ValueError, match='directory components'):
            self.gc.fetch_layer(['../other'], force=True)

    def test_fetch_layer_preserves_existing_on_download_error(self, tmp_path):
        gcgis_dir = tmp_path / 'gcgis'
        existing = gcgis_dir / 'Street Centerline'
        existing.mkdir(parents=True)
        sentinel = existing / 'good.shp'
        sentinel.write_text('original-good-data')

        fake_bwg = MagicMock()
        fake_bwg.module.get_data_path.return_value = tmp_path

        with patch.object(self.gc, 'bwg', fake_bwg), \
             patch.object(self.gc, 'submit_job', side_effect=RuntimeError('GIS down')):
            with pytest.raises(RuntimeError, match='GIS down'):
                self.gc.fetch_layer(['Street Centerline'], force=True)

        assert sentinel.exists()
        assert sentinel.read_text() == 'original-good-data'

    def test_fetch_layer_preserves_existing_on_zero_feature_export(self, tmp_path):
        gcgis_dir = tmp_path / 'gcgis'
        existing = gcgis_dir / 'Street Centerline'
        existing.mkdir(parents=True)
        sentinel = existing / 'good.shp'
        sentinel.write_text('original-good-data')

        zip_path = gcgis_dir / 'job123.zip'
        with zipfile.ZipFile(zip_path, 'w') as zf:
            zf.writestr('Street_Centerline.shp', b'stub')

        fake_bwg = MagicMock()
        fake_bwg.module.get_data_path.return_value = tmp_path

        with patch.object(self.gc, 'bwg', fake_bwg), \
             patch.object(self.gc, 'submit_job', return_value='job123'), \
             patch.object(self.gc, 'download_job_output', return_value=zip_path), \
             patch.object(self.gc, '_count_shapefile_features', return_value=0):
            with pytest.raises(ValueError, match='0 features'):
                self.gc.fetch_layer(['Street Centerline'], force=True)

        assert sentinel.exists()
        assert sentinel.read_text() == 'original-good-data'
        assert not any(p.name.startswith('.Street Centerline.stage.') for p in gcgis_dir.iterdir())

    def test_fetch_layer_replaces_when_valid(self, tmp_path):
        gcgis_dir = tmp_path / 'gcgis'
        existing = gcgis_dir / 'Street Centerline'
        existing.mkdir(parents=True)
        (existing / 'old.shp').write_text('old')

        zip_path = gcgis_dir / 'job456.zip'
        with zipfile.ZipFile(zip_path, 'w') as zf:
            zf.writestr('new.shp', b'new-data')

        fake_bwg = MagicMock()
        fake_bwg.module.get_data_path.return_value = tmp_path

        with patch.object(self.gc, 'bwg', fake_bwg), \
             patch.object(self.gc, 'submit_job', return_value='job456'), \
             patch.object(self.gc, 'download_job_output', return_value=zip_path), \
             patch.object(self.gc, '_count_shapefile_features', return_value=35254):
            out = self.gc.fetch_layer(['Street Centerline'], force=True)

        assert out == existing
        assert (existing / 'new.shp').read_bytes() == b'new-data'
        assert not (existing / 'old.shp').exists()
        assert not zip_path.exists()

    def test_fetch_paginated_mapserver_rejects_truncated(self):
        fake_requests = MagicMock()
        meta = MagicMock()
        meta.json.return_value = {'name': 'Sidewalk', 'maxRecordCount': 2, 'objectIdField': 'OBJECTID'}
        cnt = MagicMock()
        cnt.json.return_value = {'count': 5}
        page = MagicMock()
        page.json.return_value = {
            'features': [
                {'type': 'Feature', 'properties': {'OBJECTID': 1}, 'geometry': {'type': 'LineString', 'coordinates': [[0, 0], [1, 1]]}},
            ],
        }
        fake_requests.get.side_effect = [meta, cnt, page]

        with patch.object(self.gc.mrsm, 'attempt_import', return_value=(fake_requests, gpd, None)):
            with pytest.raises(ValueError, match='Incomplete paginated fetch'):
                self.gc.fetch_paginated_mapserver('https://example.invalid/MapServer', layer_id=0)


class TestGmapsGuards:
    @pytest.fixture(autouse=True)
    def _load(self):
        self.gmaps = _load_plugin('gmaps.py', 'gmaps_test')

    def _kml(self, count: int) -> bytes:
        placemarks = ''.join(
            f'<Placemark><name>Owner | Seg {i}</name>'
            f'<LineString><coordinates>-82.4,34.8,0 -82.3,34.9,0</coordinates></LineString>'
            f'</Placemark>'
            for i in range(count)
        )
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
            f'{placemarks}</Document></kml>'
        ).encode('utf-8')

    def test_rejects_empty_kml(self):
        resp = MagicMock(content=self._kml(0))
        fake_requests = MagicMock()
        fake_requests.get.return_value = resp
        pipe = _make_pipe({'gmaps': {'map_id': 'abc', 'min_rows': 10}})

        with patch.object(self.gmaps.mrsm, 'attempt_import', return_value=(fake_requests, gpd, shapely)):
            with pytest.raises(ValueError, match='0 line features'):
                self.gmaps.fetch(pipe)

    def test_rejects_below_min_rows(self):
        resp = MagicMock(content=self._kml(3))
        fake_requests = MagicMock()
        fake_requests.get.return_value = resp
        pipe = _make_pipe({'gmaps': {'map_id': 'abc', 'min_rows': 10}})

        with patch.object(self.gmaps.mrsm, 'attempt_import', return_value=(fake_requests, gpd, shapely)):
            with pytest.raises(ValueError, match='below minimum 10'):
                self.gmaps.fetch(pipe)

    def test_rejects_non_xml_error_page(self):
        resp = MagicMock(content=b'<!DOCTYPE html><html><body><br>Sign in</body></html>')
        fake_requests = MagicMock()
        fake_requests.get.return_value = resp
        pipe = _make_pipe({'gmaps': {'map_id': 'abc'}})

        with patch.object(self.gmaps.mrsm, 'attempt_import', return_value=(fake_requests, gpd, shapely)):
            with pytest.raises(ValueError, match='valid KML XML'):
                self.gmaps.fetch(pipe)

    def test_rejects_non_kml_xml_error_page(self):
        resp = MagicMock(content=b'<html><body>Sign in</body></html>')
        fake_requests = MagicMock()
        fake_requests.get.return_value = resp
        pipe = _make_pipe({'gmaps': {'map_id': 'abc'}})

        with patch.object(self.gmaps.mrsm, 'attempt_import', return_value=(fake_requests, gpd, shapely)):
            with pytest.raises(ValueError, match='0 line features'):
                self.gmaps.fetch(pipe)

    def test_accepts_valid_kml(self):
        resp = MagicMock(content=self._kml(12))
        fake_requests = MagicMock()
        fake_requests.get.return_value = resp
        pipe = _make_pipe({'gmaps': {'map_id': 'abc', 'min_rows': 10}})

        with patch.object(self.gmaps.mrsm, 'attempt_import', return_value=(fake_requests, gpd, shapely)):
            gdf = self.gmaps.fetch(pipe)
        assert len(gdf) == 12


class TestWotrComposeAndJobContract:
    def _load_yaml(self, rel_path: str) -> dict:
        return yaml.safe_load((REPO_ROOT / rel_path).read_text())

    def _pipes_by_key(self, data: dict) -> dict[tuple[str, str, str | None], dict]:
        return {
            (p['connector'], p['metric'], p.get('location')): p['parameters']
            for p in data['pipes']
        }

    def test_wotr_snapshot_pipes_use_replace_and_deltas_preserves_history(self):
        wotr = self._pipes_by_key(self._load_yaml('projects/who-owns-the-roads.yaml'))
        county = self._pipes_by_key(self._load_yaml('projects/county.yaml'))
        srt = self._pipes_by_key(self._load_yaml('projects/srt.yaml'))

        # County source pipe uses transactional replace + completeness guards.
        cl = county[('plugin:greenville-county', 'Transportation', 'TRA_STREETCL')]
        assert cl['fetch']['replace'] is True
        assert cl['greenville-county']['min_rows'] >= 20000
        assert set(cl['greenville-county']['required_columns']) >= {'FACILITYID', 'FEAT_CODE', 'LABEL', 'geometry'}

        # SRT pipes use transactional replace + min_rows guard on gmaps root.
        assert srt[('plugin:gmaps', 'srt_segments', 'srt')]['fetch']['replace'] is True
        assert srt[('plugin:gmaps', 'srt_segments', 'srt')]['gmaps']['min_rows'] >= 10
        for loc in ('owners', 'green', 'blue', 'orange', 'gold', 'connectors'):
            assert srt[('sql:bwg', 'srt_segments', loc)]['fetch']['replace'] is True

        # WOTR snapshot pipes use transactional replace.
        snapshot_metrics = [
            'contact_info', 'road_types', 'jcodes_road_types', 'srt', 'roads', 'roads_clip',
            'roads_interstate_highway', 'roads_us_highway', 'roads_state_road',
            'roads_interstate_us_state', 'roads_county_road', 'roads_municipal_road',
            'roads_private', 'road_total_lengths', 'road_total_lengths_miles',
        ]
        for metric in snapshot_metrics:
            params = wotr[('sql:bwg', metric, 'Roads')]
            assert params.get('fetch', {}).get('replace') is True, f'{metric} missing fetch.replace'

        # roads_deltas MUST NOT use replace so historical versions are never cleared.
        deltas = wotr[('sql:bwg', 'roads_deltas', 'Roads')]
        assert not deltas.get('fetch', {}).get('replace', False)
        assert deltas['hypertable'] is False
        assert deltas.get('verify', {}).get('chunk_days', 0) >= 3650
        assert '"Last Edited" IS NOT NULL' in deltas['sql']

        # roads indexes Last Edited to speed up roads_deltas scans.
        roads = wotr[('sql:bwg', 'roads', 'Roads')]
        assert roads['indices'].get('last_edited') == 'Last Edited'

    def test_roads_clip_and_county_road_sql_optimizations(self):
        wotr = self._pipes_by_key(self._load_yaml('projects/who-owns-the-roads.yaml'))

        clip_sql = wotr[('sql:bwg', 'roads_clip', 'Roads')]['sql']
        assert 'ST_Covers' in clip_sql
        assert 'MATERIALIZED' in clip_sql
        assert clip_sql.count('ST_Intersection(') == 1
        assert 'ST_CollectionExtract(' in clip_sql
        assert 'NOT ST_IsEmpty(' in clip_sql

        county_sql = wotr[('sql:bwg', 'roads_county_road', 'Roads')]['sql']
        assert 'ST_Subdivide(' in county_sql
        assert 'ORDER BY district_num' in county_sql

    def test_prod_job_never_drops_wotr_tables(self):
        job_src = (REPO_ROOT / 'scripts' / 'prod' / 'create_jobs.py').read_text()
        # Extract the bwg-who-owns-the-roads definition without executing Job.start().
        fake_jobs_mod = types.ModuleType('meerschaum.jobs')
        fake_jobs_mod.Job = MagicMock()
        ns = {}
        with patch.dict(sys.modules, {'meerschaum.jobs': fake_jobs_mod}), \
             patch.object(sys, 'argv', ['create_jobs.py', '__none__']):
            exec(compile(job_src, 'create_jobs.py', 'exec'), ns)
        wotr_args = ns['JOBS']['bwg-who-owns-the-roads']
        payload = json.loads(wotr_args[-1])
        line = payload['sub_args_line']
        assert 'drop pipes' not in line
        assert "fetch layer 'Street Centerline' -f" in line
        assert 'sync pipelines who-owns-the-roads -i sql:bwg' in line
