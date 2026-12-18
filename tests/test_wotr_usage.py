"""Exercise the write-only endpoint without sending any production events."""
import importlib.util
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

path = Path(__file__).resolve().parents[1] / 'plugins' / 'wotr-usage.py'
spec = importlib.util.spec_from_file_location('wotr_usage', path)
usage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(usage)
URL = '/wotr/usage'


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    usage.init_app(app)
    rows = []
    monkeypatch.setattr(usage, '_write', rows.append)
    origin = 'https://mrsm.bwgvl.org'
    client = TestClient(app, base_url=origin, headers={
        'Origin': origin, 'X-Real-IP': '2001:db8::12', 'X-Forwarded-For': '192.0.2.99',
    })
    view = dict(page_id=str(uuid4()), browser_id=str(uuid4()), seq=0, event='view', is_embed=True)
    return client, rows, view


def test_lookup_and_browser_identity(client):
    http, rows, body = client
    assert http.post(URL, json=body).status_code == 204
    body.update(event='search', seq=1, query="O'Neal Road", road="O'Neal Rd")
    assert http.post(URL, json=body).status_code == 204
    assert rows[0]['ip'] == '2001:db8::12'
    assert rows[0]['browser_id'] == rows[1]['browser_id']
    assert rows[1]['query'] == "O'Neal Road"
    assert rows[1]['road'] == "O'Neal Rd"
    assert http.get(URL).status_code == 405


def test_storage_blocked_and_no_results(client):
    http, rows, body = client
    body.update(event='no_results', seq=1, browser_id=None, query='missing street')
    assert http.post(URL, json=body).status_code == 204
    assert rows[0]['road'] is None and rows[0]['browser_id'] is None


@pytest.mark.parametrize('change', [
    {'ip': '192.0.2.88'}, {'lat': 34}, {'event': 'tile'}, {'page_id': 'not-a-uuid'},
    {'is_embed': 1}, {'seq': True}, {'seq': 10}, {'event': 'road', 'seq': 1},
    {'event': 'no_results', 'seq': 1, 'query': 'a' * 101},
    {'event': 'no_results', 'seq': 1, 'query': 'x\ny'},
])
def test_invalid_events(client, change):
    http, rows, body = client
    assert http.post(URL, json=body | change).status_code == 400
    assert not rows


def test_privacy_and_cross_site_requests(client):
    http, rows, body = client
    for header in ('DNT', 'Sec-GPC'):
        assert http.post(URL, json=body, headers={header: '1'}).status_code == 204
    for headers in ({'Origin': 'https://example.org'}, {'Sec-Fetch-Site': 'cross-site'}):
        assert http.post(URL, json=body, headers=headers).status_code == 403
    assert http.post(URL, json={'event': 'a' * 2100}).status_code == 413
    assert not rows


def test_limits_and_private_errors(client, monkeypatch):
    http, rows, body = client
    from types import SimpleNamespace
    monkeypatch.setattr(usage, 'time', SimpleNamespace(monotonic=lambda: 123))
    for _ in range(120):
        assert http.post(URL, json=body).status_code == 204
    assert http.post(URL, json=body).status_code == 429

    def fail(row):
        raise RuntimeError('sensitive data')

    monkeypatch.setattr(usage, '_write', fail)
    response = http.post(URL, json=body, headers={'X-Real-IP': '192.0.2.1'})
    assert response.status_code == 503
    assert not response.content
