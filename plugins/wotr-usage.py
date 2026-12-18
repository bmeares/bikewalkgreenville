"""Write-only analytics for the public WOTR map. No event or report reads over HTTP."""
from ipaddress import ip_address
import logging
import time
from uuid import UUID

import meerschaum as mrsm
from meerschaum.plugins import api_plugin

__version__ = '0.1.0'
required = []

# Keep a small vocabulary. No arbitrary properties, URLs or location coordinates.
FIELDS = {
    'view': (),
    'search': ('query', 'road'),
    'no_results': ('query',),
    'road': ('road', 'owner'),
    'owner': ('road', 'owner'),
    'phone': ('road', 'owner'),
    'email': ('road', 'owner'),
    'report': ('road', 'owner'),
}
INSERT = """
    INSERT INTO wotr_private.events
        (page_id, seq, browser_id, is_embed, event, ip, query, road, owner)
    VALUES
        (CAST(:page_id AS uuid), :seq, CAST(:browser_id AS uuid), :is_embed,
         :event, CAST(:ip AS inet), :query, :road, :owner)
    ON CONFLICT (page_id, seq) DO NOTHING
"""


def _uuid(value):
    if not isinstance(value, str) or len(value) != 36:
        raise ValueError
    result = UUID(value)
    if result.version != 4:
        raise ValueError
    return str(result)


def _event(body, real_ip):
    if not isinstance(body, dict):
        raise ValueError
    event = body.get('event')
    if not isinstance(event, str) or event not in FIELDS:
        raise ValueError
    if set(body) != {'page_id', 'browser_id', 'seq', 'is_embed', 'event', *FIELDS[event]}:
        raise ValueError
    seq = body['seq']
    if type(seq) is not int or not 0 <= seq <= 10000 or (seq == 0) != (event == 'view'):
        raise ValueError
    if not isinstance(body['is_embed'], bool):
        raise ValueError
    row = dict(
        page_id=_uuid(body['page_id']), seq=seq,
        browser_id=_uuid(body['browser_id']) if body['browser_id'] is not None else None,
        is_embed=body['is_embed'], event=event, ip=str(ip_address(real_ip)) if real_ip else None,
        query=None, road=None, owner=None,
    )
    for field in FIELDS[event]:
        value = body[field]
        if not isinstance(value, str) or not value.strip() or not value.isprintable():
            raise ValueError
        if len(value) > (100 if field == 'query' else 200):
            raise ValueError
        row[field] = value.strip()
    return row


def _write(row):
    mrsm.get_connector('sql:bwg').exec(INSERT, row)


@api_plugin
def init_app(app):
    from fastapi import Request, Response
    from starlette.concurrency import run_in_threadpool

    # Per worker, reset together once a minute. Only the event loop touches
    # this bounded dictionary, before the database write leaves that loop.
    counts = {}
    window = 0

    @app.post('/wotr/usage', include_in_schema=False)
    async def usage(request: Request):
        nonlocal window
        headers = request.headers
        if headers.get('sec-fetch-site', 'same-origin') != 'same-origin':
            return Response(status_code=403)
        host = headers.get('host', '')
        scheme = 'http' if host.split(':')[0] in ('127.0.0.1', 'localhost') else 'https'
        if headers.get('origin') != f'{scheme}://{host}':
            return Response(status_code=403)
        if headers.get('content-type', '').split(';')[0].lower() != 'application/json':
            return Response(status_code=415)
        if headers.get('sec-gpc') == '1' or headers.get('dnt') == '1':
            return Response(status_code=204)
        if len(await request.body()) > 2048:
            return Response(status_code=413)
        try:
            # Production nginx overwrites this header and proxies to loopback.
            # Never use a client-supplied IP from JSON or the X-Forwarded-For chain.
            row = _event(await request.json(), headers.get('x-real-ip'))
        except (ValueError, RecursionError):
            return Response(status_code=400)
        minute = int(time.monotonic() // 60)
        if minute != window:
            counts.clear()
            window = minute
        ip = row['ip']
        if counts.get(ip, 0) >= 120 or (ip not in counts and len(counts) >= 4096):
            return Response(status_code=429)
        counts[ip] = counts.get(ip, 0) + 1
        try:
            await run_in_threadpool(_write, row)
        except Exception as exc:
            # Driver messages can contain the SQL parameters.
            logging.getLogger(__name__).error('WOTR usage write failed (%s)', type(exc).__name__)
            return Response(status_code=503)
        return Response(status_code=204)
