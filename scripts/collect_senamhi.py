"""Consulta SENAMHI desde esta red y publica documentos validados por SSH en WAKI."""
import argparse
import asyncio
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if not (ROOT / 'app/integrations/senamhi.py').is_file():
    ROOT = ROOT / 'proy_WAKI'
sys.path.insert(0, str(ROOT))

# El recolector siempre consulta HTTPS oficial; no vuelve a leer su propia copia.
os.environ.pop('SENAMHI_RELAY_FILE', None)
from app.integrations.senamhi import SenamhiProvider, STATIONS
from app.integrations.senamhi_discharge import SenamhiDischargeProvider, DISCHARGE_STATIONS
from app.integrations.senamhi_weather import SenamhiWeatherProvider, WEATHER_STATIONS


class Capture:
    def __init__(self, documents):
        super().__init__()
        self.documents = documents

    async def get_public_document(self, url, accept='text/html'):
        content = await super().get_public_document(url, accept)
        self.documents[url] = {'fetched_at': datetime.now(timezone.utc).isoformat(),
                               'content_type': accept, 'sha256': hashlib.sha256(content).hexdigest(),
                               'body': base64.b64encode(content).decode()}
        return content


class Levels(Capture, SenamhiProvider):
    pass


class Discharge(Capture, SenamhiDischargeProvider):
    pass


class Weather(Capture, SenamhiWeatherProvider):
    pass


async def collect():
    documents = {}
    jobs = [('levels', Levels(documents), STATIONS['chillon']),
            *[('discharge-' + station.code, Discharge(documents), station) for station in DISCHARGE_STATIONS],
            ('weather', Weather(documents), WEATHER_STATIONS['chillon'])]
    async def fetch(name, provider, station):
        data = await provider.fetch(station)
        rows = data.readings if hasattr(data, 'readings') else data
        if not rows:
            raise ValueError('La fuente no tiene lecturas: ' + name)
        return name, len(rows)
    results = await asyncio.gather(*(fetch(*job) for job in jobs), return_exceptions=True)
    summary = {}
    failures = {}
    for (name, _, _), result in zip(jobs, results):
        if isinstance(result, BaseException):
            failures[name] = {'error': type(result).__name__, 'detail': str(result)}
        else:
            summary[result[0]] = result[1]
    if not summary:
        raise RuntimeError('Ninguna fuente SENAMHI pudo validarse: ' + json.dumps(failures, ensure_ascii=False))
    return {'version': 1, 'collected_at': datetime.now(timezone.utc).isoformat(),
            'documents': documents, 'source_errors': failures}, summary


REMOTE = r'''
import asyncio,json,os,sqlite3,sys,tempfile
from datetime import datetime,timezone
from pathlib import Path
from app.config import Settings
from app.db.database import Database
from app.integrations.senamhi import SenamhiProvider,STATIONS
from app.integrations.senamhi_discharge import SenamhiDischargeProvider,DISCHARGE_STATIONS
from app.integrations.senamhi_weather import SenamhiWeatherProvider,WEATHER_STATIONS
from app.repositories.hydrology import HydrologyRepository
from app.repositories.discharge import DischargeRepository
from app.repositories.weather import WeatherRepository
settings=Settings(_env_file=None)
folder=settings.data_dir/'senamhi-relay'
folder.mkdir(exist_ok=True)
bundle=json.load(sys.stdin)
temporary=None
try:
    with tempfile.NamedTemporaryFile(mode='w',dir=folder,suffix='.pending',delete=False) as file:
        temporary=Path(file.name)
        json.dump(bundle,file)
    os.environ['SENAMHI_RELAY_FILE']=str(temporary)
    database=Database(settings.database_path)
    jobs=[('levels',HydrologyRepository(database),STATIONS['chillon'],SenamhiProvider()),
          *[('discharge-'+station.code,DischargeRepository(database),station,SenamhiDischargeProvider())
            for station in DISCHARGE_STATIONS],
          ('weather',WeatherRepository(database),WEATHER_STATIONS['chillon'],SenamhiWeatherProvider())]
    async def validate():
        return await asyncio.gather(*(provider.fetch(station) for _,_,station,provider in jobs),return_exceptions=True)
    results=asyncio.run(validate())
    if all(isinstance(result,BaseException) for result in results):
        raise RuntimeError('Ninguna fuente validada en AWS; se conserva la copia anterior.')
    backup=folder/'before-first-sync.sqlite3'
    if not backup.exists():
        with sqlite3.connect(settings.database_path) as source,sqlite3.connect(backup) as target:
            source.backup(target)
    # Guardar mediante los repositorios originales; ninguna tabla IoT se modifica.
    fetched=bundle['collected_at']
    completed=datetime.now(timezone.utc).isoformat()
    counts={}
    failures={}
    for (name,repository,station,_),result in zip(jobs,results):
        if isinstance(result,BaseException):
            repository.record_error(station.code,fetched)
            failures[name]={'error':type(result).__name__,'detail':str(result)}
        else:
            repository.save(station.code,result,fetched,completed)
            counts[name]=len(result.readings if hasattr(result,'readings') else result)
    temporary.replace(folder/'documents.json')
    print(json.dumps({'published':True,'collected_at':fetched,'validated':counts,
                      'partial':bool(failures),'source_errors':failures},ensure_ascii=False))
finally:
    if temporary is not None:
        temporary.unlink(missing_ok=True)
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publish', action='store_true')
    parser.add_argument('--host', required=True)
    parser.add_argument('--key', type=Path, required=True)
    parser.add_argument('--known-hosts', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    bundle, summary = asyncio.run(collect())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix('.pending')
    temporary.write_text(json.dumps(bundle))
    temporary.replace(args.output)
    print(json.dumps({'collected_at': bundle['collected_at'], 'validated': summary,
                      'source_errors': bundle['source_errors']},ensure_ascii=False), flush=True)
    if args.publish:
        ssh = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', '-o', 'StrictHostKeyChecking=yes',
               '-o', 'UserKnownHostsFile=' + str(args.known_hosts), '-o', 'UpdateHostKeys=no',
               '-o', 'ControlMaster=no', '-o', 'ControlPath=none', '-i', str(args.key), 'ubuntu@' + args.host]
        command = 'sudo -n docker exec -i waki-waki-1 python -c ' + shlex.quote(REMOTE)
        result = subprocess.run(ssh + [command], input=json.dumps(bundle).encode(), capture_output=True, timeout=120)
        if result.returncode:
            raise RuntimeError(result.stderr.decode(errors='replace')[:3000])
        print(result.stdout.decode().strip(), flush=True)


if __name__ == '__main__':
    main()
