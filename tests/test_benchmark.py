import csv
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from benchmark import QUERIES, fetch, load, normalize
from generate import VOLUMES, generate


class ParcelTrackTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def test_seed_and_distribution(self):
        volume = VOLUMES[10000]
        first = generate(self.root / 'one', volume, 42)
        second = generate(self.root / 'two', volume, 42)
        other = generate(self.root / 'three', volume, 43)
        self.assertEqual(first, second)
        self.assertNotEqual(first['csv_sha256'], other['csv_sha256'])
        self.assertEqual(first['counts'], dict(zip(
            ('customers', 'warehouses', 'parcels', 'tracking_events'), (500, 20, 2000, 10000),
        )))
        self.assertTrue(0.75 <= first['delivered_share'] <= 0.90)
        self.assertEqual(first['cases_for_parcel'], 32)
        with (self.root / 'one' / 'tracking_events.csv').open(newline='') as source:
            events = list(csv.reader(source))
        self.assertGreater(sum(row[2] == '1' for row in events), 2 * sum(row[2] == '20' for row in events))
        self.assertTrue(all(len(row[4]) == 19 for row in events))

    def test_sql_and_constraints(self):
        source = self.root / 'fixtures'
        source.mkdir()
        fixture = {
            'customers': [(1, 'Ann')],
            'warehouses': [(1, 'North', 'A'), (2, 'South', 'B'), (3, 'Empty', 'C')],
            'parcels': [(1, 1, 'delivered', 10), (2, 1, 'created', 20)],
            'tracking_events': [
                (i, 1, 1, 'scanned', f'2026-01-01 00:00:{i % 2:02}') for i in range(1, 14)
            ] + [(14, 2, 1, 'scanned', '2026-01-01 00:00:00'),
                 (15, 2, 2, 'scanned', '2026-01-01 00:00:01')],
        }
        for table, rows in fixture.items():
            with (source / (table + '.csv')).open('w', newline='') as stream:
                csv.writer(stream).writerows(rows)

        with sqlite3.connect(self.root / 'fixture.sqlite3', isolation_level=None) as db:
            db.execute('PRAGMA foreign_keys = ON')
            load(db, 'SQLite', source)
            execute = lambda key: fetch(db.cursor(), 'SQLite', QUERIES[key], 1)
            self.assertEqual([row[0] for row in execute('Q1')], list(range(1, 14)))
            self.assertEqual(execute('Q2'), [(1, 1, 'delivered', 10)])
            self.assertEqual([row[0] for row in execute('Q3')], [13, 11, 9, 7, 5, 3, 1, 12, 10, 8])
            self.assertEqual(execute('Q4'), [(1, 'North', 14, 2), (2, 'South', 1, 1)])
            for statement in (
                "INSERT INTO parcels VALUES (3, 999, 'created', 1)",
                "INSERT INTO parcels VALUES (3, 1, 'created', 0)",
                "INSERT INTO parcels VALUES (1, 1, 'created', 1)",
                "INSERT INTO warehouses VALUES (4, NULL, 'A')",
                "INSERT INTO tracking_events VALUES (16, 88, 1, 'scanned', '2026-01-01 00:00:00')",
                "INSERT INTO tracking_events VALUES (16, 1, 88, 'scanned', '2026-01-01 00:00:00')",
            ):
                with self.subTest(statement=statement), self.assertRaises(sqlite3.IntegrityError):
                    db.execute(statement)
        self.assertEqual(normalize('Q1', [(1, datetime(2026, 1, 1, tzinfo=timezone.utc))]),
                         normalize('Q1', [(1, '2026-01-01 00:00:00')]))
        self.assertEqual(normalize('Q2', [(2,), (1,)]), [(1,), (2,)])
