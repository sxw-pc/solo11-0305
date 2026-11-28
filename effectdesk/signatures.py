"""Stage indivisible duplex signatures from a real impression run."""

import json
import sqlite3
from contextlib import closing

from .store import ContractError, dump, token


class Signatures:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS signatures (name TEXT PRIMARY KEY, leaves TEXT NOT NULL, source TEXT NOT NULL UNIQUE, used INTEGER NOT NULL DEFAULT 0)')

    def stage(self, name, impression_db, run, leaves):
        with closing(sqlite3.connect(impression_db)) as source:
            proof = source.execute('SELECT receipt, pages FROM impression_runs WHERE run=?', (token(run),)).fetchone()
        if proof is None:
            raise ContractError('unknown physical impression')
        if len(leaves) < 1 or any(len(leaf) != 2 for leaf in leaves):
            raise ContractError('signature needs duplex leaves')
        pages = [token(page) for leaf in leaves for page in leaf]
        if sorted(pages) != sorted(json.loads(proof[1])):
            raise ContractError('duplex pages differ from physical impression')
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('INSERT INTO signatures(name,leaves,source) VALUES (?,?,?)', (token(name), dump(leaves), proof[0]))

    def available(self):
        with closing(sqlite3.connect(self.path)) as db:
            return dict((name, json.loads(leaves)) for name, leaves in db.execute('SELECT name,leaves FROM signatures WHERE used=0 ORDER BY name'))


def open_signature(db, name, turned):
    row = db.execute('SELECT leaves,source FROM signatures WHERE name=? AND used=0', (token(name),)).fetchone()
    if row is None:
        raise ContractError('signature is not available')
    leaves, proof = json.loads(row[0]), row[1]
    if turned:
        leaves = [leaf[::-1] for leaf in reversed(leaves)]
    return leaves, proof
