"""Expose an irreversible proof raster from existing impression evidence."""

import json
import sqlite3
from contextlib import closing

from .store import ContractError, dump, token
from .tone_drum import ToneDrum


class RasterPress:
    def __init__(self, path):
        self.path = path
        self.drum = ToneDrum(path)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS proofs (name TEXT PRIMARY KEY, receipt TEXT NOT NULL)')

    def print_row(self, name, press, run, page, marks):
        with closing(sqlite3.connect(press)) as db:
            source = db.execute('SELECT receipt,pages FROM impression_runs WHERE run=?', (token(run),)).fetchone()
        if source is None or page not in json.loads(source[1]):
            raise ContractError('page is not backed by the impression')
        if not isinstance(marks, str) or not 1 <= len(marks) <= 8:
            raise ContractError('invalid proof marks')
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute('BEGIN IMMEDIATE')
            with db:
                calibration = db.execute('SELECT revision,marks FROM drum ORDER BY revision DESC LIMIT 1').fetchone()
                if calibration is None:
                    raise ContractError('no calibrated drum')
                levels = json.loads(calibration[1])
                if any(mark not in levels for mark in marks):
                    raise ContractError('unknown drum mark')
                values = [levels[mark] for mark in marks]
                if any(a + b > 9 for a, b in zip(values, values[1:])):
                    raise ContractError('adjacent raster cells overload the print head')
                receipt = {'proof': token(name), 'source': source[0], 'page': page, 'drum': calibration[0],
                           'marks': marks, 'values': values}
                previous = db.execute('SELECT receipt FROM proofs WHERE name=?', (name,)).fetchone()
                if previous is not None:
                    raise ContractError('a physical proof is already printed')
                db.execute('INSERT INTO proofs VALUES (?,?)', (name, dump(receipt)))
                return receipt

    def completed(self, name):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute('SELECT receipt FROM proofs WHERE name=?', (token(name),)).fetchone()
        return None if row is None else json.loads(row[0])
