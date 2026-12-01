"""Keep a versioned mapping from drum marks to physical proof density."""

import json
import sqlite3
from contextlib import closing

from .store import ContractError, dump, number, token


class ToneDrum:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS drum (revision INTEGER PRIMARY KEY, marks TEXT NOT NULL)')

    def fit(self, revision, marks):
        number(revision, 1)
        if not marks or any(len(token(sign)) != 1 or number(tone) > 9 for sign, tone in marks.items()):
            raise ContractError('invalid drum calibration')
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute('BEGIN IMMEDIATE')
            with db:
                latest = db.execute('SELECT MAX(revision) FROM drum').fetchone()[0] or 0
                if revision != latest + 1:
                    raise ContractError('drum revisions must be consecutive')
                db.execute('INSERT INTO drum VALUES (?,?)', (revision, dump(marks)))

    def current(self):
        """Read the actually mounted calibration: the newest fitted revision."""
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute('SELECT revision,marks FROM drum ORDER BY revision DESC LIMIT 1').fetchone()
        return None if row is None else {'revision': row[0], 'marks': json.loads(row[1])}
