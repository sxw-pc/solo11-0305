"""Apply one lamp pulse simultaneously to real simulated photographic negatives."""

import json
import sqlite3
from contextlib import closing

from .store import ContractError, dump, token


class Platen:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS negatives (
                    name TEXT PRIMARY KEY, source TEXT NOT NULL UNIQUE,
                    cells TEXT NOT NULL, doses TEXT NOT NULL, developed INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS masks (name TEXT PRIMARY KEY, weights TEXT NOT NULL, spent INTEGER NOT NULL DEFAULT 0);
            ''')

    def mount(self, name, press, run, cells):
        with closing(sqlite3.connect(press)) as db:
            impression = db.execute('SELECT receipt, pages FROM impression_runs WHERE run=?', (token(run),)).fetchone()
        if impression is None or len(cells) != 2 or sorted(cells) != sorted(json.loads(impression[1])):
            raise ContractError('negative does not match a two-cell impression')
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('INSERT INTO negatives(name,source,cells,doses) VALUES (?,?,?,?)',
                       (token(name), impression[0], dump(cells), dump([0, 0])))

    def configure(self, mask, weights):
        if any(len(v) != 2 or any(type(n) is not int or not 0 <= n <= 5 for n in v) for v in weights.values()):
            raise ContractError('invalid lamp profile')
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('INSERT INTO masks(name,weights) VALUES (?,?) ON CONFLICT(name) DO UPDATE SET weights=excluded.weights',
                       (token(mask), dump(weights)))

    def pulse(self, mask):
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute('BEGIN IMMEDIATE')
            with db:
                row = db.execute('SELECT weights,spent FROM masks WHERE name=?', (token(mask),)).fetchone()
                if row is None:
                    raise ContractError('unknown lamp profile')
                if row[1]:
                    raise ContractError('lamp profile already spent')
                weights = json.loads(row[0])
                db.execute('UPDATE masks SET spent=1 WHERE name=?', (mask,))
                after = {}
                for name, doses in db.execute('SELECT name,doses FROM negatives WHERE developed=0').fetchall():
                    after[name] = [previous + extra for previous, extra in zip(json.loads(doses), weights.get(name, [0, 0]))]
                    db.execute('UPDATE negatives SET doses=? WHERE name=?', (dump(after[name]), name))
                return after

    def readings(self):
        with closing(sqlite3.connect(self.path)) as db:
            return {name: json.loads(doses) for name, doses in db.execute('SELECT name,doses FROM negatives ORDER BY name')}
