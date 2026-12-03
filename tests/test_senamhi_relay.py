import asyncio
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json

import pytest

from app.integrations.senamhi import InvalidStationData, MAGDALENA, SenamhiProvider


def bundle_for(content, age=0):
    return {'version': 1, 'documents': {MAGDALENA.source_url: {
        'fetched_at': (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat(),
        'content_type': 'text/html', 'sha256': hashlib.sha256(content).hexdigest(),
        'body': base64.b64encode(content).decode()}}}


def test_relay_validates_real_station_document_without_network(tmp_path, monkeypatch):
    fixture = (__import__('pathlib').Path(__file__).parent / 'fixtures/senamhi-magdalena-chart.html').read_bytes()
    path = tmp_path / 'documents.json'
    path.write_text(json.dumps(bundle_for(fixture)))
    monkeypatch.setenv('SENAMHI_RELAY_FILE', str(path))
    readings = asyncio.run(SenamhiProvider().fetch(MAGDALENA))
    assert readings[-1].level_m == 1.345
    path.write_text(json.dumps(bundle_for(fixture.replace(b'111151', b'999999'))))
    with pytest.raises(InvalidStationData):
        asyncio.run(SenamhiProvider().fetch(MAGDALENA))


@pytest.mark.parametrize('case', ['old', 'future', 'naive', 'corrupt', 'missing', 'wrong-format'])
def test_relay_rejects_stale_or_invalid_documents(tmp_path, case):
    path = tmp_path / 'documents.json'
    data = bundle_for(b'official document', age=7201 if case == 'old' else -301 if case == 'future' else 0)
    document = data['documents'][MAGDALENA.source_url]
    if case == 'naive':
        document['fetched_at'] = '2026-01-01T00:00:00'
    elif case == 'corrupt':
        document['body'] = base64.b64encode(b'changed').decode()
    elif case == 'missing':
        data['documents'].clear()
    elif case == 'wrong-format':
        document['content_type'] = 'application/json'
    path.write_text(json.dumps(data))
    with pytest.raises(InvalidStationData):
        SenamhiProvider.get_relay_document(path, MAGDALENA.source_url, 'text/html')
