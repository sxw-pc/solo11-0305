"""Develop an actual mounted negative within a per-cell dose tolerance."""

import json
import sqlite3
from contextlib import closing

from .exposure import Platen
from .store import ContractError, dump, number, token


class Developer:
    def __init__(self, path):
        self.path = path
        self.platen = Platen(path)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS developed_plates (work TEXT PRIMARY KEY, receipt TEXT NOT NULL)')

    @staticmethod
    def _check_tolerance(tolerance):
        if len(tolerance) != 2 or any(len(bounds) != 2 or number(bounds[0]) > number(bounds[1]) for bounds in tolerance):
            raise ContractError('invalid development tolerance')

    def inspect(self, negative, tolerance):
        """Evaluate a negative against tolerance without developing it.

        A rehearsal of :meth:`develop`: it reads the actual accumulated
        doses and decides whether every cell sits inside its own bound. It
        writes no receipt and issues no development certificate.
        """
        self._check_tolerance(tolerance)
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute('SELECT source,cells,doses FROM negatives WHERE name=? AND developed=0',
                             (token(negative),)).fetchone()
            if row is None:
                raise ContractError('negative unavailable')
            doses = json.loads(row[2])
            eligible = all(lo <= value <= hi for value, (lo, hi) in zip(doses, tolerance))
            return {
                'negative': negative,
                'source': row[0],
                'cells': json.loads(row[1]),
                'doses': doses,
                'eligible': eligible,
            }

    def develop(self, work, negative, tolerance):
        self._check_tolerance(tolerance)
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute('BEGIN IMMEDIATE')
            with db:
                row = db.execute('SELECT source,cells,doses FROM negatives WHERE name=? AND developed=0', (token(negative),)).fetchone()
                if row is None:
                    raise ContractError('negative unavailable')
                doses = json.loads(row[2])
                if any(not lo <= value <= hi for value, (lo, hi) in zip(doses, tolerance)):
                    raise ContractError('negative is outside exposure tolerance')
                result = {'work': token(work), 'negative': negative, 'source': row[0], 'cells': json.loads(row[1]), 'doses': doses}
                db.execute('INSERT INTO developed_plates VALUES (?,?)', (work, dump(result)))
                db.execute('UPDATE negatives SET developed=1 WHERE name=?', (negative,))
                return result

    def completed(self, work):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute('SELECT receipt FROM developed_plates WHERE work=?', (token(work),)).fetchone()
        return None if row is None else json.loads(row[0])


class LampPlan:
    """Compile a development order into a flash sequence that can actually deliver.

    The plan is only an order of already-configured masks: rehearsing it
    walks the *actual* durable rack state with :meth:`Platen.preview`,
    applying each mask to every undeveloped plate (plates already shipped
    receive nothing), and never spends a mask or issues a certificate.
    Execution replays the same sequence with real, durable pulses and then
    develops the target negative only when its two real cell doses each
    fall inside the requested tolerance.
    """

    def __init__(self, platen, sequence):
        self.platen = platen
        self.sequence = [token(mask) for mask in sequence]

    def rehearsal(self):
        """In-memory projection of the whole sequence, keyed by negative name.

        Every :meth:`Platen.preview` is computed from the same unchanged
        durable base, so each mask's contribution is its delta over that
        base; the deltas accumulate on top of the actual rack doses.
        """
        base = self.platen.rack()
        projected = {name: list(doses) for name, doses in base.items()}
        for mask in self.sequence:
            flashed = self.platen.preview(mask)
            for name, doses in flashed.items():
                if name not in projected:
                    projected[name] = list(doses)
                else:
                    projected[name] = [acc + (now - before) for acc, now, before
                                       in zip(projected[name], doses, base[name])]
        return projected

    def feasible(self, target, tolerance):
        """True only when the rehearsal ends with the target inside tolerance."""
        try:
            doses = self.rehearsal().get(target)
        except ContractError:
            return False
        if doses is None:
            return False
        return all(lo <= value <= hi for value, (lo, hi) in zip(doses, tolerance))

    def execute(self, developer, work, target, tolerance):
        """Spend the planned masks for real, then sign out the target plate."""
        for mask in self.sequence:
            self.platen.pulse(mask)
        return developer.develop(work, target, tolerance)
