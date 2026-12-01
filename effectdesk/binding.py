"""Bind real duplex signatures and store the reading sequence of the product.

Two approved binding orders can want the same physical signatures, but the
station can only ship one piece: :meth:`Bindery.bind` claims the actual
originals inside an immediate transaction and verifies the reading it produced
from the whole-signature orientations.  :class:`BindingOrder` is a binding
commitment (the work order with its one approved arrangement and required
reading); :meth:`Bindery.precheck` is a read-only admission search that picks
two signatures still on the rack and the legal whole-signature directions
that can fulfill the order, without consuming anything;
:meth:`Bindery.fulfill` runs that admitted plan through the real
:meth:`Bindery.bind` entry.
"""

import json
import sqlite3
from contextlib import closing

from .signatures import (
    MAX_ON_RACK,
    Signatures,
    open_signature,
    orient_whole_signature,
    signature_reading,
)
from .store import ContractError, dump, token


ARRANGEMENTS = ('nest', 'series')


def arrange_leaves(outer, inner, arrangement):
    """Place already-oriented whole signatures at the approved positions.

    ``nest`` interleaves the inner signature inside the wrapping outer
    signature at its middle legal slot; ``series`` reads the outer signature
    first and then the inner one (front-to-back assembly).
    """
    if arrangement == 'nest':
        middle = len(outer) // 2
        if len(outer) < 2 or len(outer) % 2:
            raise ContractError('outer signature cannot wrap')
        return outer[:middle] + inner + outer[middle:]
    if arrangement == 'series':
        return list(outer) + list(inner)
    raise ContractError('invalid binding arrangement')


def arranged_reading(outer, inner, arrangement):
    """The page sequence produced by orienting and placing two signatures."""
    return signature_reading(arrange_leaves(outer, inner, arrangement))


class BindingOrder:
    """A binding commitment / work order.

    ``name`` is the delivered book's original number (so the finished piece can
    be retrieved by it after a cold reopen).  ``target`` is the required
    reading sequence and ``arrangement`` is the only binding method the order
    approves (``nest`` for an interleaved album, ``series`` for a sequential
    manual).  ``approved_by`` records the independent approval authority.

    ``outer``/``inner`` may optionally pin the exact physical selection the
    approval promises as ``[signature_name, whole_turned]``; when omitted the
    admission entry picks any two live signatures that can fulfill the order.
    """

    def __init__(self, name, target, arrangement, approved_by=None,
                 outer=None, inner=None):
        self.name = token(name)
        if not isinstance(target, (list, tuple)) or len(target) == 0:
            raise ContractError('binding order needs a target reading')
        self.target = [token(page) for page in target]
        if arrangement not in ARRANGEMENTS:
            raise ContractError('invalid binding arrangement')
        self.arrangement = arrangement
        self.approved_by = None if approved_by is None else token(approved_by)
        self.outer = self._selection(outer)
        self.inner = self._selection(inner)

    @staticmethod
    def _selection(value):
        if value is None:
            return None
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise ContractError('signature selection needs [name, turned]')
        return [token(value[0]), bool(value[1])]

    @classmethod
    def coerce(cls, order):
        if isinstance(order, cls):
            return order
        if isinstance(order, dict):
            try:
                return cls(order['name'], order['target'], order['arrangement'],
                           approved_by=order.get('approved_by'),
                           outer=order.get('outer'), inner=order.get('inner'))
            except KeyError as error:
                raise ContractError(f'binding order is missing {error}') from error
        raise ContractError('invalid binding order')

    def as_dict(self):
        return {'name': self.name, 'target': self.target,
                'arrangement': self.arrangement, 'approved_by': self.approved_by,
                'outer': self.outer, 'inner': self.inner}


# The commitment object is the same work-order concept under the floor's
# vocabulary; these aliases keep the entry points discoverable.
WorkOrder = BindingOrder
Commitment = BindingOrder
BindingCommitment = BindingOrder


class Bindery:
    def __init__(self, path, max_on_rack=MAX_ON_RACK):
        self.path = path
        self.rack = Signatures(path, max_on_rack=max_on_rack)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS bound (name TEXT PRIMARY KEY, proof TEXT NOT NULL)')
            db.execute('''CREATE TABLE IF NOT EXISTS work_orders (
                name TEXT PRIMARY KEY,
                arrangement TEXT NOT NULL,
                target TEXT NOT NULL,
                approved_by TEXT,
                status TEXT NOT NULL DEFAULT 'committed',
                plan TEXT
            )''')

    def bind(self, name, outer, inner, arrangement, target):
        """Claim two live whole signatures and bind them, verifying reading.

        This is the real execution entry: both signatures are opened inside one
        immediate transaction, which only succeeds for ``used=0`` originals;
        the produced reading must equal the approved target; then the bound
        piece is recorded and both physical signatures are occupied
        (``used=1``) atomically.
        """
        first, turn_first = outer
        second, turn_second = inner
        if first == second or arrangement not in ARRANGEMENTS:
            raise ContractError('invalid binding arrangement')
        target = [token(page) for page in target]
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute('BEGIN IMMEDIATE')
            with db:
                left, left_proof = open_signature(db, first, turn_first)
                right, right_proof = open_signature(db, second, turn_second)
                leaves = arrange_leaves(left, right, arrangement)
                reading = signature_reading(leaves)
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

    # -- binding commitments (work-order ledger) ---------------------------------

    def commit_order(self, order):
        """Record a binding commitment.

        The station works one current work order at a time: a second, different
        order cannot be committed while one is still ``committed``.  A
        fulfilled order is terminal and a later shift may commit a new one.
        """
        order = BindingOrder.coerce(order)
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute('BEGIN IMMEDIATE')
            with db:
                current = db.execute(
                    "SELECT name FROM work_orders WHERE status='committed' ORDER BY rowid"
                ).fetchall()
                if current and current[0][0] != order.name:
                    raise ContractError(
                        f'current work order {current[0][0]!r} is not finished')
                db.execute('''INSERT INTO work_orders(name,arrangement,target,approved_by,status,plan)
                               VALUES (?,?,?,?,'committed',NULL)
                               ON CONFLICT(name) DO UPDATE SET
                                 arrangement=excluded.arrangement,
                                 target=excluded.target,
                                 approved_by=excluded.approved_by,
                                 status='committed', plan=NULL''',
                           (order.name, order.arrangement, dump(order.target),
                            order.approved_by))
        return self.order_record(order.name)

    # Floor-facing alias for making the promise.
    commit = commit_order
    promise = commit_order

    def order_record(self, name):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                'SELECT name,arrangement,target,approved_by,status,plan FROM work_orders WHERE name=?',
                (token(name),)).fetchone()
        if row is None:
            return None
        return {'name': row[0], 'arrangement': row[1], 'target': json.loads(row[2]),
                'approved_by': row[3], 'status': row[4],
                'plan': None if row[5] is None else json.loads(row[5])}

    def committed_order(self, name):
        record = self.order_record(name)
        if record is None or record['status'] != 'committed':
            raise ContractError(f'no current work order {name!r}')
        return BindingOrder(record['name'], record['target'], record['arrangement'],
                            approved_by=record['approved_by'])

    def orders(self):
        with closing(sqlite3.connect(self.path)) as db:
            names = [row[0] for row in db.execute('SELECT name FROM work_orders ORDER BY rowid')]
        return [self.order_record(name) for name in names]

    def current_order(self):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT name FROM work_orders WHERE status='committed' ORDER BY rowid LIMIT 1"
            ).fetchone()
        return None if row is None else self.order_record(row[0])

    # -- admission: read-only selection of two live whole signatures -------------

    def _admission_candidates(self, order, rack):
        """Yield ``(outer_name, outer_turned, inner_name, inner_turned)``.

        Only the two legal whole-signature directions (as staged / whole
        turned) are enumerated, and only distinct physical signatures that
        are still on the rack.  The order's approved arrangement is fixed by
        the caller; the other arrangement is never tried.
        """
        if order.outer is not None or order.inner is not None:
            if order.outer is None or order.inner is None:
                raise ContractError('commitment must pin both signatures or neither')
            outer_name, turn_outer = order.outer
            inner_name, turn_inner = order.inner
            if outer_name == inner_name:
                raise ContractError('invalid binding arrangement')
            if outer_name not in rack or inner_name not in rack:
                raise ContractError('committed signature is not on the rack')
            yield outer_name, turn_outer, inner_name, turn_inner
            return

        names = sorted(rack)
        for outer_name in names:
            for inner_name in names:
                if outer_name == inner_name:
                    continue
                for turn_outer in (False, True):
                    for turn_inner in (False, True):
                        yield outer_name, turn_outer, inner_name, turn_inner

    def precheck(self, order):
        """Admit an order without consuming anything.

        Searches the signatures currently on the rack for two distinct physical
        originals and the legal whole-signature directions whose reading under
        the order's own approved arrangement equals the required target.
        Returns the admitted plan (including the print-run receipts) or raises
        :class:`ContractError` when no legal physical realization exists.  No
        table is written and no signature is marked used.
        """
        order = BindingOrder.coerce(order)
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(
                'SELECT name,leaves,source FROM signatures WHERE used=0 ORDER BY name'
            ).fetchall()
        rack = {name: (json.loads(leaves), source) for name, leaves, source in rows}

        for outer_name, turn_outer, inner_name, turn_inner in self._admission_candidates(order, rack):
            outer_raw, outer_source = rack[outer_name]
            inner_raw, inner_source = rack[inner_name]
            outer = orient_whole_signature(outer_raw, turn_outer)
            inner = orient_whole_signature(inner_raw, turn_inner)
            try:
                reading = arranged_reading(outer, inner, order.arrangement)
            except ContractError:
                continue
            if reading == order.target:
                return {
                    'status': 'admitted',
                    'order': order.name,
                    'arrangement': order.arrangement,
                    'outer': [outer_name, bool(turn_outer)],
                    'inner': [inner_name, bool(turn_inner)],
                    'reading': reading,
                    'signatures': [[outer_name, bool(turn_outer), outer_source],
                                   [inner_name, bool(turn_inner), inner_source]],
                }
        raise ContractError(
            f'no legal whole-signature arrangement can fulfill work order {order.name!r}')

    # Floor-facing alias for the admission decision.
    admit = precheck
    preview = precheck

    def can_fulfill(self, order):
        """Boolean admission probe that never consumes physical signatures."""
        try:
            self.precheck(order)
        except ContractError:
            return False
        return True

    # -- execution entry: admit then really claim and bind ----------------------

    def fulfill(self, order=None, *, name=None):
        """Pick the two live signatures that realize the order and bind them.

        With ``order`` given (a :class:`BindingOrder` or dict) it is admitted
        and executed directly.  With ``name`` given the persisted current
        commitment is loaded and executed.  The real :meth:`bind` call re-checks
        availability and reading inside its claim transaction, so a plan that
        became stale (another order consumed the originals) is refused and the
        consumed originals can never be borrowed.
        """
        if order is None:
            if name is None:
                raise ContractError('a binding order or committed order name is required')
            order = self.committed_order(name)
        else:
            order = BindingOrder.coerce(order)

        plan = self.precheck(order)
        result = self.bind(order.name, plan['outer'], plan['inner'],
                           order.arrangement, order.target)
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute('BEGIN IMMEDIATE')
            with db:
                db.execute('''INSERT INTO work_orders(name,arrangement,target,approved_by,status,plan)
                               VALUES (?,?,?,?,'fulfilled',?)
                               ON CONFLICT(name) DO UPDATE SET
                                 arrangement=excluded.arrangement,
                                 target=excluded.target,
                                 approved_by=excluded.approved_by,
                                 status='fulfilled', plan=excluded.plan''',
                           (order.name, order.arrangement, dump(order.target),
                            order.approved_by, dump(plan)))
        result['commitment'] = {'name': order.name, 'status': 'fulfilled'}
        return result

    # Floor-facing aliases for the actual dispatch entry.
    execute = fulfill
    dispatch = fulfill
    bind_order = fulfill
