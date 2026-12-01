"""Apply one lamp pulse simultaneously to real simulated photographic negatives."""

import json
import sqlite3
from contextlib import closing

from .store import ContractError, dump, token


class Platen:
    """Durable lamp rack: mounted negatives, one-time mask profiles and pulses.

    A pulse accumulates the mask's per-plate weights onto every negative that
    is still on the rack (not yet developed) in one transaction, and spends
    the mask so it can never flash again. Developed negatives keep their
    frozen doses forever: reopening the database or reconfiguring the spent
    mask cannot revive a flash or rewrite an accumulated dose.
    """

    MAX_PLATES = 3
    MAX_MASKS = 5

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
        name = token(name)
        with closing(sqlite3.connect(self.path)) as db, db:
            occupied = db.execute('SELECT COUNT(*) FROM negatives WHERE developed=0').fetchone()[0]
            if occupied >= self.MAX_PLATES:
                raise ContractError('platen rack already holds three negatives')
            db.execute('INSERT INTO negatives(name,source,cells,doses) VALUES (?,?,?,?)',
                       (name, impression[0], dump(cells), dump([0, 0])))

    def configure(self, mask, weights):
        mask = token(mask)
        if any(len(v) != 2 or any(type(n) is not int or not 0 <= n <= 5 for n in v) for v in weights.values()):
            raise ContractError('invalid lamp profile')
        with closing(sqlite3.connect(self.path)) as db, db:
            existing = db.execute('SELECT 1 FROM masks WHERE name=?', (mask,)).fetchone()
            if existing is None and db.execute('SELECT COUNT(*) FROM masks').fetchone()[0] >= self.MAX_MASKS:
                raise ContractError('mask cabinet already holds five profiles')
            db.execute('INSERT INTO masks(name,weights) VALUES (?,?) ON CONFLICT(name) DO UPDATE SET weights=excluded.weights',
                       (mask, dump(weights)))

    def pulse(self, mask):
        mask = token(mask)
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute('BEGIN IMMEDIATE')
            with db:
                row = db.execute('SELECT weights,spent FROM masks WHERE name=?', (mask,)).fetchone()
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

    def preview(self, mask):
        """Project one flash from durable state without spending the mask.

        Mirrors :meth:`pulse` exactly, including the refusal of unknown or
        spent profiles, but writes nothing: the rehearsal consumes no mask
        and changes no dose.
        """
        mask = token(mask)
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute('SELECT weights,spent FROM masks WHERE name=?', (mask,)).fetchone()
            if row is None:
                raise ContractError('unknown lamp profile')
            if row[1]:
                raise ContractError('lamp profile already spent')
            weights = json.loads(row[0])
            projection = {}
            for name, doses in db.execute('SELECT name,doses FROM negatives WHERE developed=0').fetchall():
                projection[name] = [previous + extra for previous, extra in zip(json.loads(doses), weights.get(name, [0, 0]))]
            return projection

    def rack(self):
        """Actual accumulated doses of every negative still on the rack."""
        with closing(sqlite3.connect(self.path)) as db:
            return {name: json.loads(doses) for name, doses in
                    db.execute('SELECT name,doses FROM negatives WHERE developed=0 ORDER BY name')}

    def profiles(self):
        """Configured mask profiles with their durable spent state."""
        with closing(sqlite3.connect(self.path)) as db:
            return {name: {'weights': json.loads(weights), 'spent': bool(spent)}
                    for name, weights, spent in db.execute('SELECT name,weights,spent FROM masks ORDER BY name')}

    def readings(self):
        with closing(sqlite3.connect(self.path)) as db:
            return {name: json.loads(doses) for name, doses in db.execute('SELECT name,doses FROM negatives ORDER BY name')}
