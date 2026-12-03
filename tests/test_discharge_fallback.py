import asyncio
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest

from app.integrations.senamhi import InvalidStationData
from app.integrations.senamhi_discharge import (
    CHART_URL, METADATA_URL, DISCHARGE_STATIONS, SenamhiDischargeProvider,
    chart_url_for_window,
)

FIXTURES = Path(__file__).parent / 'fixtures'
STATION = DISCHARGE_STATIONS[1]


def metadata_url():
    return METADATA_URL + '?' + urlencode({
        'service': 'WFS', 'version': '1.0.0', 'request': 'GetFeature',
        'typeName': 'g_dbphisis:estaciones_monitoreo',
        'featureID': 'estaciones_monitoreo.' + STATION.code, 'outputFormat': 'application/json',
    })


def test_empty_catalog_queries_live_chart_and_keeps_published_timestamps():
    calls = []
    def respond(request):
        calls.append(str(request.url))
        if request.url.path.endswith('/ows'):
            return httpx.Response(200, json={'type': 'FeatureCollection', 'features': []})
        assert str(request.url).startswith(CHART_URL + '?')
        return httpx.Response(200, headers={'content-type': 'text/html'},
                              content=(FIXTURES / 'senamhi-discharge-111151.html').read_bytes())
    before = datetime.now(timezone.utc).replace(microsecond=0)
    result = asyncio.run(SenamhiDischargeProvider(httpx.MockTransport(respond)).fetch(STATION))
    query = parse_qs(urlsplit(result.source_url).query)
    anchor = datetime.strptime(query['fecha_hora'][0], '%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc)
    assert before <= anchor <= datetime.now(timezone.utc)
    assert query['id'] == ['111151'] and query['variable'] == ['CAUDAL']
    assert result.readings[-1].observed_at == datetime(2026, 10, 29, 15, tzinfo=timezone.utc)
    assert result.readings[-1].discharge_m3s == 2.1542
    assert len(calls) == 2


def relay_bundle(source_url, *, age=0, html=None):
    fetched = (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat()
    def doc(body, kind):
        return {'fetched_at': fetched, 'content_type': kind,
                'body': base64.b64encode(body).decode(), 'sha256': hashlib.sha256(body).hexdigest()}
    metadata = json.dumps({'type': 'FeatureCollection', 'features': []}).encode()
    body = html if html is not None else (FIXTURES / 'senamhi-discharge-111151.html').read_bytes()
    return {'version': 1, 'documents': {
        metadata_url(): doc(metadata, 'application/json'), source_url: doc(body, 'text/html'),
    }}


def test_relay_uses_recorded_chart_window_without_rebuilding_url(tmp_path, monkeypatch):
    source_url = chart_url_for_window(STATION, datetime(2026, 10, 29, 16, tzinfo=timezone.utc))
    path = tmp_path / 'documents.json'
    path.write_text(json.dumps(relay_bundle(source_url)))
    monkeypatch.setenv('SENAMHI_RELAY_FILE', str(path))
    def no_network(request):
        raise AssertionError('El puente no debe consultar otra red ni cambiar la ventana del documento')
    result = asyncio.run(SenamhiDischargeProvider(httpx.MockTransport(no_network)).fetch(STATION))
    assert result.source_url == source_url
    assert result.readings[-1].discharge_m3s == 2.1542


@pytest.mark.parametrize('case', ['wrong-host', 'wrong-station-url', 'wrong-station-body', 'old-chart', 'corrupt'])
def test_relay_fallback_rejects_wrong_or_stale_chart(tmp_path, monkeypatch, case):
    source_url = chart_url_for_window(STATION, datetime(2026, 10, 29, 16, tzinfo=timezone.utc))
    if case == 'wrong-host':
        source_url = source_url.replace('www.senamhi.gob.pe', 'example.com')
    elif case == 'wrong-station-url':
        source_url = source_url.replace('id=111151', 'id=47E9F488')
    html = (FIXTURES / 'senamhi-discharge-111151.html').read_bytes()
    if case == 'wrong-station-body':
        html = html.replace(b'"codEstacion":"111151"', b'"codEstacion":"47E9F488"')
    bundle = relay_bundle(source_url, html=html)
    if case == 'old-chart':
        bundle['documents'][source_url]['fetched_at'] = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    elif case == 'corrupt':
        bundle['documents'][source_url]['sha256'] = '0' * 64
    path = tmp_path / 'documents.json'
    path.write_text(json.dumps(bundle))
    monkeypatch.setenv('SENAMHI_RELAY_FILE', str(path))
    with pytest.raises(InvalidStationData):
        asyncio.run(SenamhiDischargeProvider().fetch(STATION))


def test_nonempty_wrong_station_is_rejected_without_fallback():
    metadata = json.loads((FIXTURES / 'senamhi-discharge-metadata.json').read_text())
    metadata['features'] = [item for item in metadata['features'] if item['id'].endswith('.111151')]
    metadata['features'][0]['properties']['variable'] = 'N'
    calls = []
    def respond(request):
        calls.append(str(request.url))
        return httpx.Response(200, json=metadata)
    with pytest.raises(InvalidStationData, match='no coincide'):
        asyncio.run(SenamhiDischargeProvider(httpx.MockTransport(respond)).fetch(STATION))
    assert calls == [metadata_url()]
