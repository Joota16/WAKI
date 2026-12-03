import asyncio
import base64
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlencode

import pytest

from app.db.database import Database
from app.integrations.senamhi import MAGDALENA
from app.integrations.senamhi_discharge import (
    DISCHARGE_STATIONS, METADATA_URL, chart_url_from_metadata, chart_url_for_window,
)
from app.integrations.senamhi_weather import WEATHER_STATIONS
from app.repositories.discharge import DischargeRepository
from app.repositories.hydrology import HydrologyRepository
from app.schemas.hydrology import DischargeBatch, DischargeReading

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / 'fixtures'
spec = importlib.util.spec_from_file_location('senamhi_collector', ROOT / 'scripts/collect_senamhi.py')
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


@pytest.mark.parametrize('all_fail', [False, True])
def test_collection_isolates_station_failures(monkeypatch, all_fail):
    async def fetch(self, station):
        if all_fail or station.code == '111151' and isinstance(self, collector.Discharge):
            raise ValueError('Estación ausente del catálogo')
        return [object()]
    for cls in (collector.Levels, collector.Discharge, collector.Weather):
        monkeypatch.setattr(cls, 'fetch', fetch)
    if all_fail:
        with pytest.raises(RuntimeError, match='Ninguna fuente'):
            asyncio.run(collector.collect())
    else:
        bundle, summary = asyncio.run(collector.collect())
        assert set(summary) == {'levels', 'discharge-47E9F488', 'weather'}
        assert set(bundle['source_errors']) == {'discharge-111151'}


def make_bundle(with_fallback=False):
    fetched = datetime.now(timezone.utc).isoformat()
    documents = {}
    def add(url, content, kind='text/html'):
        documents[url] = {'fetched_at': fetched, 'content_type': kind,
                          'body': base64.b64encode(content).decode(),
                          'sha256': hashlib.sha256(content).hexdigest()}
    add(MAGDALENA.source_url, (FIXTURES / 'senamhi-magdalena-chart.html').read_bytes())
    add(WEATHER_STATIONS['chillon'].source_url,
        (FIXTURES / 'senamhi-weather-obrajillo.html').read_bytes())
    for station in DISCHARGE_STATIONS:
        url = METADATA_URL + '?' + urlencode({
            'service': 'WFS', 'version': '1.0.0', 'request': 'GetFeature',
            'typeName': 'g_dbphisis:estaciones_monitoreo',
            'featureID': 'estaciones_monitoreo.' + station.code, 'outputFormat': 'application/json',
        })
        metadata = json.loads((FIXTURES / 'senamhi-discharge-metadata.json').read_text())
        metadata['features'] = [item for item in metadata['features']
                                if item['id'].endswith('.' + station.code)]
        if station.code == '111151':
            metadata['features'] = []
        add(url, json.dumps(metadata).encode(), 'application/json')
        if metadata['features']:
            add(chart_url_from_metadata(metadata, station),
                (FIXTURES / ('senamhi-discharge-' + station.code + '.html')).read_bytes())
        elif with_fallback:
            add(chart_url_for_window(station, datetime(2026, 10, 29, 16, tzinfo=timezone.utc)),
                (FIXTURES / ('senamhi-discharge-' + station.code + '.html')).read_bytes())
    return {'version': 1, 'collected_at': fetched, 'documents': documents}


def run_import(data_dir, bundle):
    env = os.environ.copy()
    env['DATA_DIR'] = str(data_dir)
    return subprocess.run([sys.executable, '-c', collector.REMOTE], cwd=ROOT,
                          input=json.dumps(bundle), text=True, capture_output=True,
                          timeout=30, env=env)


def test_import_updates_valid_sources_and_preserves_unavailable_station(tmp_path):
    database = Database(tmp_path / 'waki.sqlite3')
    database.initialize()
    stamp = datetime.now(timezone.utc).isoformat()
    previous = DischargeReading(observed_at=datetime(2026, 10, 25, tzinfo=timezone.utc),
                                discharge_m3s=2.5)
    DischargeRepository(database).save('111151', DischargeBatch(readings=[previous],
                                      source_url='https://www.senamhi.gob.pe/'), stamp, stamp)
    result = run_import(tmp_path, make_bundle())
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)
    assert output['published'] and output['partial']
    assert set(output['validated']) == {'levels', 'discharge-47E9F488', 'weather'}
    assert set(output['source_errors']) == {'discharge-111151'}
    failed_state, failed_rows = DischargeRepository(database).snapshot('111151')
    assert failed_state['last_error'] == 'source_unavailable'
    assert len(failed_rows) == 1 and failed_rows[0]['discharge_m3s'] == 2.5
    level_state, levels = HydrologyRepository(database).snapshot('111151')
    assert level_state['last_error'] is None and len(levels) == 31
    assert (tmp_path / 'senamhi-relay/documents.json').is_file()


def test_import_does_not_replace_cache_if_every_source_fails(tmp_path):
    database = Database(tmp_path / 'waki.sqlite3')
    database.initialize()
    folder = tmp_path / 'senamhi-relay'
    folder.mkdir()
    previous = folder / 'documents.json'
    previous.write_text('previous snapshot')
    bundle = make_bundle()
    bundle['documents'] = {}
    result = run_import(tmp_path, bundle)
    assert result.returncode != 0
    assert previous.read_text() == 'previous snapshot'
    assert HydrologyRepository(database).snapshot('111151') == (None, [])


def test_import_accepts_valid_chart_when_catalog_station_is_missing(tmp_path):
    database = Database(tmp_path / 'waki.sqlite3')
    database.initialize()
    result = run_import(tmp_path, make_bundle(with_fallback=True))
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)
    assert output['published'] and not output['partial']
    assert output['source_errors'] == {}
    assert output['validated']['discharge-111151'] > 0
    state, rows = DischargeRepository(database).snapshot('111151')
    assert state['last_error'] is None
    assert rows[-1]['discharge_m3s'] == 2.1542
