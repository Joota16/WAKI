"""Medición local reproducible de HTTP, sondeos de salud y reportes offline.

Requiere requirements-browser.txt y Chrome/Chromium. Usa una base temporal,
sin SENAMHI, IA, notificaciones ni acceso al despliegue publicado.
"""
import argparse
import asyncio
from collections import Counter
from datetime import datetime
import hashlib
import io
import json
import math
from pathlib import Path
import platform
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from zoneinfo import ZoneInfo

import httpx
from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
ROUTES = ('/api/health', '/api/reports', '/api/cameras/chillon-01/latest',
          '/api/hydrology/chillon', '/', '/reportar')


def summary(rows):
    values = sorted(row['elapsed_ms'] for row in rows)
    success = sum(row['ok'] for row in rows)
    def percentile(p):
        return round(values[max(0, math.ceil(len(values) * p) - 1)], 3) if values else None
    return {'attempts': len(rows), 'successful': success,
            'success_percent': round(100 * success / len(rows), 3) if rows else None,
            'latency_ms': {'p50': percentile(.50), 'p95': percentile(.95), 'p99': percentile(.99)},
            'status_counts': dict(Counter(str(row.get('status')) for row in rows))}


def correct_response(response, path):
    if response.status_code != 200:
        return False
    if path == '/api/health':
        return response.json().get('status') == 'ok' and response.json().get('database') == 'connected'
    if path == '/api/reports':
        return isinstance(response.json().get('items'), list)
    if path == '/api/cameras/chillon-01/latest':
        return response.json().get('camera', {}).get('id') == 'chillon-01'
    if path == '/api/hydrology/chillon':
        return response.json().get('river_id') == 'chillon'
    return '<html' in response.text.lower() and 'WAKI' in response.text


async def measure_http(url, total, concurrency):
    semaphore = asyncio.Semaphore(concurrency)
    async with httpx.AsyncClient(base_url=url, timeout=10,
                                 limits=httpx.Limits(max_connections=concurrency)) as client:
        for path in ROUTES:
            await client.get(path)  # Calentamiento, excluido de las mediciones.
        async def request(index):
            path = ROUTES[index % len(ROUTES)]
            async with semaphore:
                started = time.perf_counter()
                row = {'index': index, 'route': path, 'ok': False, 'status': None}
                try:
                    response = await client.get(path)
                    row.update(status=response.status_code, ok=correct_response(response, path))
                except (httpx.HTTPError, ValueError) as exc:
                    row['error'] = type(exc).__name__
                row['elapsed_ms'] = round((time.perf_counter() - started) * 1000, 3)
                return row
        return await asyncio.gather(*(request(index) for index in range(total)))


def probe_health(url, count, rows):
    origin = time.monotonic()
    with httpx.Client(base_url=url, timeout=5) as client:
        for index in range(count):
            time.sleep(max(0, origin + index - time.monotonic()))
            started = time.perf_counter()
            row = {'index': index, 'timestamp': datetime.now(ZoneInfo('America/Lima')).isoformat(),
                   'status': None, 'ok': False}
            try:
                response = client.get('/api/health')
                row.update(status=response.status_code, ok=correct_response(response, '/api/health'))
            except (httpx.HTTPError, ValueError) as exc:
                row['error'] = type(exc).__name__
            row['elapsed_ms'] = round((time.perf_counter() - started) * 1000, 3)
            rows.append(row)
    print(f'Sondeos de salud terminados: {len(rows)}', flush=True)


def open_form(context, url):
    page = context.new_page()
    page.goto(url + '/reportar')
    page.wait_for_function("document.getElementById('reportOfflineReady').textContent.includes('preparado para abrirse')")
    page.wait_for_function('navigator.serviceWorker.controller !== null')
    return page


def local_reports(page):
    return page.evaluate('WakiOutbox.list()')


def count_reports(directory):
    with sqlite3.connect(directory / 'waki.sqlite3') as db:
        return db.execute('SELECT COUNT(*) FROM reports').fetchone()[0]


def photo_bytes():
    image = Image.new('RGB', (640, 480), (60, 110, 145))
    ImageDraw.Draw(image).text((30, 30), 'WAKI - imagen sintetica de prueba', fill='white')
    stream = io.BytesIO()
    image.save(stream, 'JPEG', quality=85)
    return stream.getvalue()


def check_stored(directory, expected, normalized_hash, scenario, elapsed):
    with sqlite3.connect(directory / 'waki.sqlite3') as db:
        db.row_factory = sqlite3.Row
        result = []
        for item in expected:
            rows = db.execute('SELECT * FROM reports WHERE request_key=?', (item['id'],)).fetchall()
            row = rows[0] if len(rows) == 1 else None
            photos = db.execute('SELECT * FROM report_photos WHERE report_id=?', (row['id'],)).fetchall() if row else []
            valid_photo = len(photos) == 1 and hashlib.sha256(
                (directory / 'photos' / photos[0]['filename']).read_bytes()).hexdigest() == normalized_hash
            same_metadata = bool(row and row['observations'] == item['metadata']['observations']
                                 and row['observed_condition'] == item['metadata']['observed_condition']
                                 and datetime.fromisoformat(row['client_created_at']) == datetime.fromisoformat(item['createdAt']))
            result.append({'request_key': item['id'], 'scenario': scenario, 'stored_count': len(rows),
                           'metadata_preserved': same_metadata, 'photo_preserved': valid_photo,
                           'ok': same_metadata and valid_photo, 'batch_recovery_ms': round(elapsed * 1000, 3)})
    return result


def measure_offline(url, directory, browser_executable):
    photo = photo_bytes()
    normalized = io.BytesIO()
    Image.open(io.BytesIO(photo)).convert('RGB').save(normalized, 'JPEG', quality=90)
    normalized_hash = hashlib.sha256(normalized.getvalue()).hexdigest()
    results = []
    scenarios = [('reconnect', 30), ('close_page', 30), ('restart_browser', 40)]
    with sync_playwright() as pw:
        for scenario, count in scenarios:
            profile = directory / ('profile-' + scenario)
            def launch():
                context = pw.chromium.launch_persistent_context(profile, executable_path=browser_executable,
                                                               headless=True, viewport={'width': 390, 'height': 844})
                context.add_init_script("Object.defineProperty(ServiceWorkerRegistration.prototype, 'sync', { get: () => undefined });")
                return context
            context = launch()
            try:
                page = open_form(context, url)
                context.set_offline(True)
                if scenario == 'reconnect':
                    page.reload()  # Comprueba apertura desde caché sin red.
                for index in range(count):
                    page.locator('.citizen-risk-card[data-risk="normal"]').click()
                    page.locator('#descripcionCiudadana').fill(f'Medicion WAKI {scenario} {index:03d}')
                    page.locator('#citizenPhotoInput').set_input_files(
                        {'name': 'rio-prueba.jpg', 'mimeType': 'image/jpeg', 'buffer': photo})
                    page.wait_for_function("document.querySelectorAll('.photo-preview').length === 1 && document.getElementById('photoValidationStatus').textContent === ''")
                    page.locator('#btnSubmitCitizen').click()
                    page.wait_for_function('(n) => WakiOutbox.list().then(rows => rows.length === n)', arg=index + 1)
                expected = local_reports(page)
                before = count_reports(directory)
                if before != len(results):
                    raise RuntimeError('Un reporte llegó al servidor durante la desconexión simulada.')
                files_kept = page.evaluate('async () => { const rows = await WakiOutbox.list(); return Promise.all(rows.map(async row => (await WakiOutbox.get(row.id)).files.length)); }')
                if files_kept != [1] * count:
                    raise RuntimeError('Faltan fotografías en el almacenamiento local.')
                if scenario == 'close_page':
                    page.close()
                    page = context.new_page()
                    page.goto(url + '/reportar')
                    page.wait_for_function('globalThis.WakiOutbox !== undefined')
                elif scenario == 'restart_browser':
                    context.close()
                    context = launch()
                    context.set_offline(True)
                    page = context.new_page()
                    page.goto(url + '/reportar')
                    page.wait_for_function('globalThis.WakiOutbox !== undefined')
                restored = local_reports(page)
                if {item['id'] for item in restored} != {item['id'] for item in expected}:
                    raise RuntimeError('No se conservaron todos los reportes pendientes.')
                online_flag = page.evaluate('navigator.onLine')
                print(f'{scenario}: {count} reportes conservados; navigator.onLine={online_flag}; reconectando', flush=True)
                started = time.monotonic()
                context.set_offline(False)
                deadline = started + 75
                # No se fuerza el envío: se observa el reintento de la aplicación.
                while count_reports(directory) < before + count and time.monotonic() < deadline:
                    page.wait_for_timeout(100)
                elapsed = time.monotonic() - started
                evidence = check_stored(directory, expected, normalized_hash, scenario, elapsed)
                results.extend(evidence)
                print(f'{scenario}: {sum(row["ok"] for row in evidence)}/{count} íntegros en {elapsed:.3f}s', flush=True)
            finally:
                context.close()
    return results


def run(args):
    args.output.parent.mkdir(parents=True, exist_ok=True)
    started = datetime.now(ZoneInfo('America/Lima'))
    report = {'started_at': started.isoformat(), 'environment': {
        'scope': 'local controlled test, loopback HTTP, temporary SQLite',
        'python': platform.python_version(), 'system': platform.system(),
        'chrome': subprocess.check_output([args.browser, '--version'], text=True).strip(),
        'senamhi_enabled': False, 'ai_enabled': False, 'push_enabled': False,
        'offline_photo': 'synthetic JPEG 640x480, one per report',
        'offline_background_sync': 'disabled; application foreground retries are observed',
        'offline_viewport': '390x844; Chrome desktop emulating mobile viewport',
    }, 'protocol': {'http_requests': args.requests, 'http_concurrency': args.concurrency,
                    'health_probes': args.probes, 'health_interval_seconds': 1,
                    'offline_reports': 100, 'offline_scenarios': {'reconnect': 30, 'close_page': 30, 'restart_browser': 40}}}
    raw = {'http': [], 'health': [], 'offline': []}
    with tempfile.TemporaryDirectory(prefix='waki-measure-') as temp:
        directory = Path(temp)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        url = f'http://127.0.0.1:{port}'
        code = ('import sys; from pathlib import Path; import uvicorn; '
                'from app.main import create_app; from app.config import Settings; '
                'app=create_app(Settings(_env_file=None,data_dir=Path(sys.argv[1]),'
                'senamhi_enabled=False,push_enabled=False,model_provider="none",report_upload_timeout_seconds=10)); '
                'uvicorn.run(app,host="127.0.0.1",port=int(sys.argv[2]),log_level="warning")')
        with (directory / 'server.log').open('w') as log:
            server = subprocess.Popen([sys.executable, '-c', code, str(directory), str(port)], cwd=ROOT,
                                      stdout=log, stderr=subprocess.STDOUT)
            thread = None
            try:
                for _ in range(100):
                    if server.poll() is not None:
                        raise RuntimeError((directory / 'server.log').read_text())
                    try:
                        if httpx.get(url + '/api/health', timeout=.5).status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(.1)
                else:
                    raise RuntimeError('No arrancó el servidor local.')
                thread = threading.Thread(target=probe_health, args=(url, args.probes, raw['health']))
                thread.start()
                raw['http'] = asyncio.run(measure_http(url, args.requests, args.concurrency))
                report['http'] = summary(raw['http'])
                report['http']['by_route'] = {path: summary([row for row in raw['http'] if row['route'] == path]) for path in ROUTES}
                print('HTTP:', json.dumps(report['http'], ensure_ascii=False), flush=True)
                raw['offline'] = measure_offline(url, directory, args.browser)
                success = sum(row['ok'] for row in raw['offline'])
                report['offline'] = {'reports': len(raw['offline']), 'recovered_intact': success,
                                     'recovery_percent': 100 * success / len(raw['offline']),
                                     'duplicate_rows': sum(max(0, row['stored_count'] - 1) for row in raw['offline']),
                                     'by_scenario': {scenario: {
                                         'reports': sum(row['scenario'] == scenario for row in raw['offline']),
                                         'recovered_intact': sum(row['ok'] and row['scenario'] == scenario for row in raw['offline']),
                                         'batch_recovery_ms': next(row['batch_recovery_ms'] for row in raw['offline'] if row['scenario'] == scenario),
                                     } for scenario in ('reconnect', 'close_page', 'restart_browser')}}
            except Exception as exc:
                report['error'] = f'{type(exc).__name__}: {exc}'
                raise
            finally:
                if thread:
                    thread.join()
                report['health'] = summary(raw['health'])
                report['finished_at'] = datetime.now(ZoneInfo('America/Lima')).isoformat()
                args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
                for group, rows in raw.items():
                    target = args.output.with_name(args.output.stem + '.' + group + '.jsonl')
                    target.write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in rows))
                server.terminate()
                server.wait(timeout=15)
    print('Resultados guardados en', args.output, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--browser', default=shutil.which('google-chrome') or shutil.which('chromium'))
    parser.add_argument('--requests', type=int, default=1000)
    parser.add_argument('--concurrency', type=int, default=10)
    parser.add_argument('--probes', type=int, default=120)
    args = parser.parse_args()
    if not args.browser or min(args.requests, args.concurrency, args.probes) < 1:
        parser.error('Se requiere Chrome/Chromium y cantidades positivas.')
    run(args)
