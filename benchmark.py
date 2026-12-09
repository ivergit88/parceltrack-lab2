"""Run ParcelTrack SELECT benchmarks against local PostgreSQL and file-based SQLite."""

import argparse
import csv
import hashlib
import json
import platform
import sqlite3
import statistics
import tempfile
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import psycopg
from psycopg import sql

from generate import DEFAULT_SEED, TABLES, VOLUMES, generate

SQL = Path(__file__).resolve().parent / 'sql'
QUERIES = {f'Q{i}': (SQL / f'Q{i}.sql').read_text(encoding='utf-8').strip() for i in range(1, 5)}
TABLE_LIST = ', '.join(TABLES)
FIELD_COUNTS = dict(zip(TABLES, (2, 3, 4, 5)))
ENGINES = ('PostgreSQL', 'SQLite')
SCENARIOS = ('A', 'B')
WARMUPS = 2
REPEATS = 7
BASE_VOLUMES = (10_000, 100_000)
PG_SETTINGS = ('server_version', 'shared_buffers', 'work_mem', 'maintenance_work_mem',
               'effective_cache_size', 'max_parallel_workers_per_gather', 'jit',
               'timezone', 'synchronous_commit', 'fsync', 'random_page_cost')
SQLITE_SETTINGS = ('foreign_keys', 'automatic_index', 'journal_mode', 'synchronous',
                   'cache_size', 'page_size', 'temp_store', 'mmap_size')


@contextmanager
def postgres_database():
    # All server objects are scoped to a fresh schema in the selected database.
    with psycopg.connect(autocommit=True, prepare_threshold=None, connect_timeout=5) as db:
        if db.info.hostaddr not in ('', '127.0.0.1', '::1'):
            raise ValueError('PostgreSQL must be local (loopback or Unix socket)')
        schema = sql.Identifier(f'parceltrack_{uuid4().hex}')
        db.execute(sql.SQL('CREATE SCHEMA {}').format(schema))
        try:
            db.execute(sql.SQL('SET search_path TO {}, pg_catalog').format(schema))
            db.execute("SET timezone TO 'UTC'")
            db.execute('SET max_parallel_workers_per_gather TO 0')
            db.execute('SET jit TO off')
            yield db
        finally:
            db.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(schema))


@contextmanager
def database(engine, sqlite_path):
    if engine == 'PostgreSQL':
        with postgres_database() as db:
            yield db
    else:
        with closing(sqlite3.connect(sqlite_path, isolation_level=None, cached_statements=0)) as db:
            db.execute('PRAGMA foreign_keys = ON')
            db.execute('PRAGMA automatic_index = OFF')
            yield db


@contextmanager
def transaction(db, engine):
    if engine == 'PostgreSQL':
        with db.transaction():
            yield
    else:
        with db:
            db.execute('BEGIN')
            yield


def load(db, engine, directory):
    schema = (SQL / f'schema_{engine.lower()}.sql').read_text(encoding='utf-8')
    with transaction(db, engine):
        for statement in schema.strip().rstrip(';').split(';'):
            db.execute(statement)
        for table in TABLES:
            path = directory / f'{table}.csv'
            if engine == 'PostgreSQL':
                db.execute(f'ALTER TABLE {table} SET (autovacuum_enabled = false)')
                with db.cursor() as cursor, cursor.copy(f'COPY {table} FROM STDIN WITH (FORMAT csv)') as copy:
                    with path.open('rb') as stream:
                        while block := stream.read(1 << 20):
                            copy.write(block)
            else:
                placeholders = ', '.join(['?'] * FIELD_COUNTS[table])
                with path.open(encoding='utf-8', newline='') as stream:
                    db.executemany(f'INSERT INTO {table} VALUES ({placeholders})', csv.reader(stream))
    if engine == 'PostgreSQL':
        # Establish the visibility map once, before A; neither scenario writes data.
        db.execute(f'VACUUM (ANALYZE) {TABLE_LIST}')
    else:
        db.execute('ANALYZE')


def apply_indexes(db, engine):
    statements = (SQL / 'indexes.sql').read_text(encoding='utf-8').strip().rstrip(';').split(';')
    start = perf_counter()
    with transaction(db, engine):
        for statement in statements:
            db.execute(statement)
    elapsed_ms = (perf_counter() - start) * 1_000
    db.execute(f'ANALYZE {TABLE_LIST}' if engine == 'PostgreSQL' else 'ANALYZE')
    return elapsed_ms


def fetch(cursor, engine, query, parcel_id):
    if '?' in query:
        if engine == 'PostgreSQL':
            query = query.replace('?', '%s')
        cursor.execute(query, (parcel_id,))
    else:
        cursor.execute(query)
    return cursor.fetchall()


def timed_query(cursor, engine, query, parcel_id):
    # Assemble the statement and its parameters outside the timed region.
    params = (parcel_id,) if '?' in query else None
    if engine == 'PostgreSQL':
        query = query.replace('?', '%s')
    start = perf_counter()
    cursor.execute(query, params) if params is not None else cursor.execute(query)
    rows = cursor.fetchall()
    return (perf_counter() - start) * 1_000, rows


def normalize(query_id, rows):
    if query_id in ('Q1', 'Q3'):
        normalized = []
        for row in rows:
            timestamp = row[-1]
            date = timestamp if isinstance(timestamp, datetime) else datetime.fromisoformat(timestamp)
            if date.tzinfo is not None:
                date = date.astimezone(timezone.utc).replace(tzinfo=None)
            normalized.append((*row[:-1], date.isoformat(timespec='seconds')))
        return normalized
    return sorted(rows) if query_id == 'Q2' else rows


def explain(cursor, engine, query, parcel_id):
    prefix = 'EXPLAIN (ANALYZE, BUFFERS) ' if engine == 'PostgreSQL' else 'EXPLAIN QUERY PLAN '
    rows = fetch(cursor, engine, prefix + query, parcel_id)
    return '\n'.join(row[-1] for row in rows)


def settings(db, engine):
    if engine == 'PostgreSQL':
        values = {key: db.execute(f'SHOW {key}').fetchone()[0] for key in PG_SETTINGS}
        return {'version': values.pop('server_version'), 'driver': f'psycopg {psycopg.__version__}',
                'prepared_statements': 'off', 'connection': 'loopback' if db.info.hostaddr else 'Unix socket',
                'table_autovacuum': 'off', 'after_load': 'VACUUM (ANALYZE)', **values}
    return {'version': sqlite3.sqlite_version, 'cached_statements': 0, **{
        key: db.execute(f'PRAGMA {key}').fetchone()[0] for key in SQLITE_SETTINGS
    }}


def environment(disk, host):
    info = {'os': platform.platform(), 'host': host, 'cpu': platform.processor(), 'disk': disk,
            'python': platform.python_version()}
    if Path('/etc/os-release').exists():
        info['os'] = platform.freedesktop_os_release()['PRETTY_NAME'] + ' / ' + platform.release()
    if Path('/proc/cpuinfo').exists():
        for line in Path('/proc/cpuinfo').read_text().splitlines():
            if line.startswith('model name'):
                info['cpu'] = line.split(':', 1)[1].strip()
                break
    if Path('/proc/meminfo').exists():
        kib = int(Path('/proc/meminfo').read_text().splitlines()[0].split()[1])
        info['ram_gib'] = round(kib / 1024**2, 2)
    elif platform.system() == 'Windows':
        import ctypes
        kib = ctypes.c_ulonglong()
        if ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(kib)):
            info['ram_gib'] = round(kib.value / 1024**2, 2)
    return info


def run_engine(db, engine, data_path, metadata, references, raw, summary):
    volume = metadata['counts']['tracking_events']
    parcel_id = metadata['parcel_id']
    load(db, engine, data_path)
    actual_counts = {table: db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                     for table in TABLES}
    if actual_counts != metadata['counts']:
        raise ValueError(f'{engine}/{volume}: unexpected table counts {actual_counts}')

    plans = {}
    for scenario in SCENARIOS:
        index_ms = apply_indexes(db, engine) if scenario == 'B' else None
        plan_sections = []
        with closing(db.cursor()) as cursor:
            for query_id, query in QUERIES.items():
                for _ in range(WARMUPS):
                    fetch(cursor, engine, query, parcel_id)
                durations = []
                for _ in range(REPEATS):
                    elapsed, rows = timed_query(cursor, engine, query, parcel_id)
                    durations.append(elapsed)
                    normalized = normalize(query_id, rows)
                    reference = references.setdefault(query_id, normalized)
                    if normalized != reference:
                        raise ValueError(f'{engine}/{volume}/{scenario}/{query_id}: SELECT result differs')

                factors = {'events': volume, 'engine': engine, 'scenario': scenario, 'query': query_id}
                raw.extend({**factors, 'run': i, 'ms': t} for i, t in enumerate(durations, 1))
                checksum = hashlib.sha256(json.dumps(normalized, separators=(',', ':')).encode()).hexdigest()
                summary.append({**factors, 'rows': len(normalized), 'sha256': checksum,
                                'median_ms': statistics.median(durations), 'min_ms': min(durations),
                                'max_ms': max(durations)})

            # EXPLAIN runs after every SELECT measurement in this scenario.
            for query_id, query in QUERIES.items():
                plan_sections.append(f'[{query_id}]\n{explain(cursor, engine, query, parcel_id)}')
        plans[scenario] = '\n\n'.join(plan_sections) + '\n'
        print(f'{volume:>7} {engine:<10} {scenario} done', flush=True)
    return plans, index_ms


def write_csv(path, rows):
    with path.open('w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


def run(args):
    if args.out.exists():
        raise FileExistsError(f'Choose a new output directory: {args.out}')
    volumes = (*BASE_VOLUMES, 1_000_000) if args.include_million else BASE_VOLUMES
    metadata = {'environment': environment(args.disk, args.host), 'engines': {}, 'datasets': [],
                'warmups': WARMUPS, 'runs': REPEATS, 'seed': args.seed}
    raw, summary, indexes = [], [], []
    plans = {}
    args.workspace.mkdir(parents=True, exist_ok=True)
    for event_count in volumes:
        with tempfile.TemporaryDirectory(prefix='parceltrack-', dir=args.workspace) as scratch:
            path = Path(scratch)
            data_path = path / 'input'
            dataset = generate(data_path, VOLUMES[event_count], args.seed)
            metadata['datasets'].append(dataset)
            references = {}
            for engine in ENGINES:
                with database(engine, path / 'parceltrack.sqlite3') as db:
                    metadata['engines'][engine] = settings(db, engine)
                    scenario_plans, index_ms = run_engine(db, engine, data_path, dataset, references, raw, summary)
                indexes.append({'events': event_count, 'engine': engine, 'create_ms': index_ms})
                for scenario, plan in scenario_plans.items():
                    plans[f'{event_count}_{engine.lower()}_{scenario}.txt'] = plan

    args.out.mkdir(parents=True)
    (args.out / 'plans').mkdir()
    for filename, plan in plans.items():
        (args.out / 'plans' / filename).write_text(plan, encoding='utf-8')
    for filename, rows in (('raw.csv', raw), ('summary.csv', summary), ('index_creation.csv', indexes)):
        write_csv(args.out / filename, rows)
    (args.out / 'metadata.json').write_text(json.dumps(metadata, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print(f'{len(summary)} combinations, {len(raw)} measurements: {args.out}')


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog='Use PGDATABASE, PGHOST, PGPORT and PGUSER to connect.')
    parser.add_argument('--include-million', action='store_true')
    parser.add_argument('--seed', type=int, default=DEFAULT_SEED)
    parser.add_argument('--out', type=Path, default=Path('work/results'))
    parser.add_argument('--workspace', type=Path, default=Path('work'), help='directory on a local disk for CSV and SQLite')
    parser.add_argument('--disk', required=True, help='disk type of the PostgreSQL and SQLite files')
    parser.add_argument('--host', default='', help='optional host OS and RAM when running inside a VM')
    run(parser.parse_args())


if __name__ == '__main__':
    main()
