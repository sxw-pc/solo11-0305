"""Stage indivisible duplex signatures from a real impression run.

A signature (帖) is an indivisible stack of duplex leaves (叶片).  The paper is
already printed: leaves inside one signature can never be separated or turned
one by one.  The only physical orientation a signature may take is the whole
signature orientation -- as staged, or turned over as a single quire, which
reverses the leaf order and swaps the two sides of every leaf.
"""

import json
import sqlite3
from contextlib import closing

from .store import ContractError, dump, token

# A binding table holds at most four physical signatures at the same time.
# Signatures that have already been bound out are occupied originals and no
# longer count as being on the rack (their rows remain as evidence).
MAX_ON_RACK = 4


def validate_leaves(leaves):
    """Validate an ordered list of duplex leaves and return a copied value."""
    if not isinstance(leaves, (list, tuple)) or len(leaves) < 1:
        raise ContractError('signature needs at least one duplex leaf')
    cleaned = []
    for leaf in leaves:
        if not isinstance(leaf, (list, tuple)) or len(leaf) != 2:
            raise ContractError('signature needs duplex leaves')
        cleaned.append([token(page) for page in leaf])
    return cleaned


def orient_whole_signature(leaves, turned):
    """Return the ordered duplex leaves of one physical signature.

    ``turned=False`` keeps the staged orientation.  ``turned=True`` models
    turning the whole signature over: the leaf order is reversed first and
    then every leaf's front/back pair is swapped.  Flipping individual leaves
    while keeping the original leaf order is not a legal orientation and is
    deliberately impossible to express here.
    """
    leaves = validate_leaves(leaves)
    if not turned:
        return [list(leaf) for leaf in leaves]
    return [list(leaf[::-1]) for leaf in reversed(leaves)]


# Descriptive alias for callers that think in binding-floor vocabulary.
turn_whole_signature = orient_whole_signature


def signature_reading(leaves):
    """Flatten oriented leaves into the page sequence read through them."""
    return [page for leaf in leaves for page in leaf]


class Signatures:
    def __init__(self, path, max_on_rack=MAX_ON_RACK):
        self.path = path
        self.max_on_rack = max_on_rack
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS signatures (name TEXT PRIMARY KEY, leaves TEXT NOT NULL, source TEXT NOT NULL UNIQUE, used INTEGER NOT NULL DEFAULT 0)')

    def stage(self, name, impression_db, run, leaves):
        """Receive one physical signature from a completed impression run.

        The signature's duplex pages must match the pages recorded by the real
        impression run (backed by a local simulator receipt).  The impression
        receipt is kept as the immutable physical print-run identity, so two
        independent runs that print the same pages remain distinct originals.
        """
        name = token(name)
        leaves = validate_leaves(leaves)
        with closing(sqlite3.connect(impression_db)) as source:
            proof = source.execute('SELECT receipt, pages FROM impression_runs WHERE run=?', (token(run),)).fetchone()
        if proof is None:
            raise ContractError('unknown physical impression')
        pages = signature_reading(leaves)
        if sorted(pages) != sorted(json.loads(proof[1])):
            raise ContractError('duplex pages differ from physical impression')
        with closing(sqlite3.connect(self.path)) as db, db:
            on_rack = db.execute('SELECT COUNT(*) FROM signatures WHERE used=0').fetchone()[0]
            if on_rack >= self.max_on_rack:
                raise ContractError(
                    f'rack holds at most {self.max_on_rack} physical signatures')
            try:
                db.execute('INSERT INTO signatures(name,leaves,source) VALUES (?,?,?)',
                           (name, dump(leaves), proof[0]))
            except sqlite3.IntegrityError as error:
                raise ContractError('signature name or impression receipt already staged') from error
        return {'status': 'staged', 'name': name, 'source': proof[0], 'leaves': leaves}

    # ``receive`` is the floor entry point for the same real receipt-backed
    # intake as ``stage``.
    receive = stage

    def available(self):
        """Map every claimable (still on the rack) signature to its leaves."""
        with closing(sqlite3.connect(self.path)) as db:
            return dict((name, json.loads(leaves)) for name, leaves in db.execute('SELECT name,leaves FROM signatures WHERE used=0 ORDER BY name'))

    def records(self, available_only=True):
        """Return physical signature records with their print-run receipts."""
        sql = 'SELECT name,leaves,source,used FROM signatures'
        if available_only:
            sql += ' WHERE used=0'
        sql += ' ORDER BY name'
        with closing(sqlite3.connect(self.path)) as db:
            return [{'name': name, 'leaves': json.loads(leaves),
                     'source': source, 'used': used}
                    for name, leaves, source, used in db.execute(sql)]

    def claimable(self):
        """The whole signatures the station may still领走 (claim) right now."""
        return self.records(available_only=True)

    def count_on_rack(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute('SELECT COUNT(*) FROM signatures WHERE used=0').fetchone()[0]

    def get(self, name):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute('SELECT name,leaves,source,used FROM signatures WHERE name=?',
                             (token(name),)).fetchone()
        if row is None:
            return None
        return {'name': row[0], 'leaves': json.loads(row[1]),
                'source': row[2], 'used': row[3]}


def open_signature(db, name, turned):
    """Open one live signature inside a binding transaction.

    Only ``used=0`` originals can be opened; once a binding claims a signature
    it is marked used and this raises.  The returned leaves are the result of
    the single legal whole-signature orientation.
    """
    row = db.execute('SELECT leaves,source FROM signatures WHERE name=? AND used=0', (token(name),)).fetchone()
    if row is None:
        raise ContractError('signature is not available')
    leaves, proof = json.loads(row[0]), row[1]
    return orient_whole_signature(leaves, turned), proof
