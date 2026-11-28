"""Bind real duplex signatures and store the reading sequence of the product."""

import json
import sqlite3
from contextlib import closing

from .signatures import Signatures, open_signature
from .store import ContractError, dump, token


class Bindery:
    def __init__(self, path):
        self.path = path
        self.rack = Signatures(path)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS bound (name TEXT PRIMARY KEY, proof TEXT NOT NULL)')

    def bind(self, name, outer, inner, arrangement, target):
        first, turn_first = outer
        second, turn_second = inner
        if first == second or arrangement not in ('nest', 'series'):
            raise ContractError('invalid binding arrangement')
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute('BEGIN IMMEDIATE')
            with db:
                left, left_proof = open_signature(db, first, turn_first)
                right, right_proof = open_signature(db, second, turn_second)
                leaves = left + right
                if arrangement == 'nest':
                    middle = len(left) // 2
                    if len(left) < 2 or len(left) % 2:
                        raise ContractError('outer signature cannot wrap')
                    leaves = left[:middle] + right + left[middle:]
                reading = [page for leaf in leaves for page in leaf]
                if reading != target:
                    raise ContractError('binding reading order differs from job')
                result = {'book': token(name), 'arrangement': arrangement, 'reading': reading,
                          'signatures': [[first, turn_first, left_proof], [second, turn_second, right_proof]]}
                db.execute('INSERT INTO bound VALUES (?,?)', (name, dump(result)))
                db.execute('UPDATE signatures SET used=1 WHERE name IN (?,?)', (first, second))
                return result

    def bound(self, name):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute('SELECT proof FROM bound WHERE name=?', (token(name),)).fetchone()
        return None if row is None else json.loads(row[0])
