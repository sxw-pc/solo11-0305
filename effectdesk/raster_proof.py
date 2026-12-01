"""Expose an irreversible proof raster from existing impression evidence."""

import json
import sqlite3
from contextlib import closing

from .store import ContractError, dump, number, token
from .tone_drum import ToneDrum

HEAD_CAPACITY = 9
MAX_OPTIONS = 64


def arrange(original, tolerance, windows, levels):
    """Enumerate the code strings on one drum calibration that satisfy a work order.

    Every returned option keeps each printed cell within ``tolerance`` of the
    original, matches the original ink total of every (possibly overlapping)
    window on the same actual cell values, and never exceeds the head load.
    """
    by_tone = {}
    for mark, tone in levels.items():
        by_tone.setdefault(tone, []).append(mark)
    choices = []
    for wanted in original:
        cell = [(tone, min(marks)) for tone, marks in sorted(by_tone.items())
                if abs(tone - wanted) <= tolerance]
        if not cell:
            return [], False
        choices.append(cell)
    checks = [(start, length, sum(original[start:start + length])) for start, length in windows]
    options, truncated, marks, values = [], False, [], []

    def search(index):
        nonlocal truncated
        if truncated:
            return
        if index == len(original):
            options.append({'marks': ''.join(marks), 'values': list(values)})
            truncated = len(options) >= MAX_OPTIONS
            return
        for tone, mark in choices[index]:
            if values and values[-1] + tone > HEAD_CAPACITY:
                continue
            if all(_window_ok(values, tone, index, start, length, expected)
                   for start, length, expected in checks):
                marks.append(mark)
                values.append(tone)
                search(index + 1)
                marks.pop()
                values.pop()

    search(0)
    return sorted(options, key=lambda option: option['marks']), truncated


def _window_ok(values, tone, index, start, length, expected):
    if not start <= index < start + length:
        return True
    total = sum(values[start:index]) + tone
    return total == expected if index == start + length - 1 else total <= expected


def _order(original, tolerance, windows):
    if not isinstance(original, list) or not 1 <= len(original) <= 8 \
            or any(number(cell) > 9 for cell in original):
        raise ContractError('invalid original row')
    if number(tolerance) > 9:
        raise ContractError('invalid tolerance')
    if not isinstance(windows, list):
        raise ContractError('invalid windows')
    normalized = []
    for window in windows:
        if not isinstance(window, (list, tuple)) or len(window) != 2:
            raise ContractError('invalid window')
        start, length = number(window[0]), number(window[1], 1)
        if start + length > len(original):
            raise ContractError('window reaches beyond the row')
        normalized.append([start, length])
    return {'original': list(original), 'tolerance': tolerance, 'windows': normalized}


def _verify(values, order):
    for index, (printed, wanted) in enumerate(zip(values, order['original'])):
        if abs(printed - wanted) > order['tolerance']:
            raise ContractError(f'printed cell {index} is outside the work order tolerance')
    checks = []
    for start, length in order['windows']:
        expected = sum(order['original'][start:start + length])
        actual = sum(values[start:start + length])
        if actual != expected:
            raise ContractError(f'window at cell {start} holds {actual} ink, original needs {expected}')
        checks.append({'start': start, 'length': length, 'expected': expected, 'actual': actual})
    load = max((a + b for a, b in zip(values, values[1:])), default=0)
    return {'windows': checks, 'load': load}


class RasterPress:
    def __init__(self, path):
        self.path = path
        self.drum = ToneDrum(path)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS proofs (name TEXT PRIMARY KEY, receipt TEXT NOT NULL)')

    def plan_row(self, original, tolerance, windows):
        """Preview the printable code strings for a work order on the current drum.

        A plan is a pure read: it never signs or stores a physical proof.
        """
        order = _order(original, tolerance, windows)
        calibration = self.drum.current()
        if calibration is None:
            raise ContractError('no calibrated drum')
        options, truncated = arrange(order['original'], order['tolerance'], order['windows'],
                                     calibration['marks'])
        return {'status': 'planned' if options else 'no_feasible_marks',
                'drum': calibration['revision'], **order, 'options': options, 'truncated': truncated}

    def deliver(self, name, press, run, page, original, tolerance, windows, approver, marks):
        """Physically print one approved code string against the current drum."""
        order = {'original': original, 'tolerance': tolerance, 'windows': windows}
        return self.print_row(name, press, run, page, marks, order=order, approver=approver)

    def print_row(self, name, press, run, page, marks, order=None, approver=None):
        with closing(sqlite3.connect(press)) as db:
            source = db.execute('SELECT receipt,pages FROM impression_runs WHERE run=?', (token(run),)).fetchone()
        if source is None or page not in json.loads(source[1]):
            raise ContractError('page is not backed by the impression')
        if not isinstance(marks, str) or not 1 <= len(marks) <= 8:
            raise ContractError('invalid proof marks')
        if (order is None) != (approver is None):
            raise ContractError('delivery needs both a work order and an approver')
        if order is not None:
            if not isinstance(order, dict):
                raise ContractError('invalid work order')
            order = _order(order.get('original'), order.get('tolerance'), order.get('windows'))
            if len(marks) != len(order['original']):
                raise ContractError('marks do not match the work order row')
            approver = token(approver)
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
                if any(a + b > HEAD_CAPACITY for a, b in zip(values, values[1:])):
                    raise ContractError('adjacent raster cells overload the print head')
                receipt = {'proof': token(name), 'source': source[0], 'page': page, 'drum': calibration[0],
                           'marks': marks, 'values': values}
                if order is not None:
                    receipt['order'] = order
                    receipt['approved_by'] = approver
                    receipt['verification'] = _verify(values, order)
                previous = db.execute('SELECT receipt FROM proofs WHERE name=?', (name,)).fetchone()
                if previous is not None:
                    raise ContractError('a physical proof is already printed')
                db.execute('INSERT INTO proofs VALUES (?,?)', (name, dump(receipt)))
                return receipt

    def completed(self, name):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute('SELECT receipt FROM proofs WHERE name=?', (token(name),)).fetchone()
        return None if row is None else json.loads(row[0])
