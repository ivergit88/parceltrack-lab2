"""Generate the same CSV input for both databases."""

import argparse
import csv
import hashlib
import json
import random
from datetime import datetime, timedelta
from pathlib import Path

TABLES = ('customers', 'warehouses', 'parcels', 'tracking_events')
VOLUMES = {
    10_000: (500, 20, 2_000, 10_000),
    100_000: (5_000, 20, 20_000, 100_000),
    1_000_000: (50_000, 20, 200_000, 1_000_000),
}
PARCEL_ID = 1
PARCEL_EVENTS = 32
DEFAULT_SEED = 42
START_UTC = datetime(2026, 1, 1)
CITIES = ('Moscow', 'Kazan', 'Perm', 'Ufa', 'Omsk')
EVENT_TYPES = ('accepted', 'scanned', 'departed', 'arrived', 'delivered')


def tracking_events(rng, parcel_count, event_count):
    for event_id in range(1, event_count + 1):
        # 70% of remaining events go to the first tenth of eligible parcels.
        if event_id <= PARCEL_EVENTS:
            parcel_id = PARCEL_ID
        else:
            high = 1 + parcel_count // 10 if rng.random() < 0.70 else parcel_count
            parcel_id = rng.randint(2, high)
        # 75% of draws are concentrated in four warehouses.
        warehouse_id = rng.randint(1, 4 if rng.random() < 0.75 else 20)
        event_type = rng.choice(EVENT_TYPES)
        # Parcel #1 has timestamp ties, so Q3 always exercises its ID tiebreaker.
        seconds = rng.randrange(12 if parcel_id == PARCEL_ID else 30 * 86400)
        utc_time = START_UTC + timedelta(seconds=seconds)
        yield event_id, parcel_id, warehouse_id, event_type, utc_time.isoformat(sep=' ', timespec='seconds')


def generate(directory, volume, seed):
    directory.mkdir(parents=True, exist_ok=False)
    customer_count, warehouse_count, parcel_count, event_count = volume
    rng = random.Random(seed)
    delivered = parcel_count * 82 // 100
    in_transit = parcel_count * 12 // 100
    statuses = ['delivered'] * delivered + ['in_transit'] * in_transit
    statuses.extend(['created'] * (parcel_count - len(statuses)))
    rng.shuffle(statuses)

    customers = ((i, f'Customer {i:06d}') for i in range(1, customer_count + 1))
    warehouses = ((i, f'Warehouse {i:02d}', CITIES[(i - 1) % len(CITIES)])
                  for i in range(1, warehouse_count + 1))
    parcels = ((i, rng.randint(1, customer_count), status, rng.randint(50, 30_000))
               for i, status in enumerate(statuses, 1))
    events = tracking_events(rng, parcel_count, event_count)

    digests = {}
    for table, rows in zip(TABLES, (customers, warehouses, parcels, events)):
        path = directory / f'{table}.csv'
        with path.open('w', encoding='utf-8', newline='') as stream:
            csv.writer(stream, lineterminator='\n').writerows(rows)
        with path.open('rb') as stream:
            digests[table] = hashlib.file_digest(stream, 'sha256').hexdigest()

    return {
        'seed': seed, 'counts': dict(zip(TABLES, volume)), 'parcel_id': PARCEL_ID,
        'cases_for_parcel': PARCEL_EVENTS, 'delivered': delivered,
        'delivered_share': delivered / parcel_count, 'csv_sha256': digests,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--events', type=int, choices=VOLUMES, required=True)
    parser.add_argument('--seed', type=int, default=DEFAULT_SEED)
    parser.add_argument('--out', type=Path, required=True, help='new directory for the CSV files')
    args = parser.parse_args()
    metadata = generate(args.out, VOLUMES[args.events], args.seed)
    (args.out / 'dataset.json').write_text(json.dumps(metadata, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
