"""Binding admission: commitments, whole-signature orientations and real claims.

The scenario encoded here is the binding floor spec:

* Two duplex signatures O and I are indivisible quires.  Reading order is
  produced only by a whole-signature direction (as staged, or whole-turned =
  reverse leaf order plus swap each leaf's sides) at the arrangement the work
  order approves (``nest`` interleave or ``series`` front/back assembly).
  Per-leaf flips and page-identical but physically distinct signatures are
  never interchangeable.
* Two approved orders contesting one physical rack can ship only one piece;
  pre-checks are read-only, and after the first piece the other qualified
  reading must not borrow the consumed originals.  The two paths are walked on
  two identical initial libraries, and the losing path is also retried on the
  first library.
* Bound pieces, their reading sequences and their print-run receipts survive
  legal intake and a cold reopen.  New orders only use signatures still on the
  rack: O2/J cannot ship the interleave order, but the later independent I2
  run lets O2/I2 ship it; the old album's O/I stay unclaimable.
* The rack holds at most four live physical signatures and the station keeps
  at most one current work order.
"""

import tempfile
import unittest
from pathlib import Path

from effectdesk.binding import BindingOrder, Bindery, arranged_reading
from effectdesk.signatures import orient_whole_signature
from effectdesk.store import ContractError, connect
from test_effectdesk import send


O_LEAVES = [['p1', 'p2'], ['p7', 'p8']]
I_LEAVES = [['p6', 'p5'], ['p4', 'p3']]
# J has the same page set as I but a different physical leaf arrangement.
J_LEAVES = [['p6', 'p5'], ['p3', 'p4']]

NEST_READING = [f'p{i}' for i in range(1, 9)]
SERIES_READING = ['p1', 'p2', 'p7', 'p8', 'p3', 'p4', 'p5', 'p6']


def make_press(root):
    """Create the offline middleware press DB with the atlas contract."""
    press_path = Path(root) / 'press.sqlite'
    db = connect(press_path)
    send(db, 'contract', 'contract', operation='atlas', revision=1, scope='bindery',
         ttl=1000, effects={'overlay': 'required'}, aliases={})
    return press_path, db


def print_signature(db, sig_name, leaves, *, edition=1):
    """Run one real impression pipeline and return the impression run id.

    The submit event id is the signature name so the middleware request id is
    the physical signature id used by the binding floor.  Distinct editions
    keep independent print runs with identical page sets (O2/I2/J) as
    distinct semantic requests and therefore distinct receipt-backed runs.
    """
    sheets = [page for leaf in leaves for page in leaf]
    send(db, sig_name, 'submit', tenant='blue', operation='atlas',
         client_key=f'key-{sig_name}',
         body={'artifact': 'Atlas', 'edition': edition, 'sheets': sheets})
    send(db, f'plan-{sig_name}', 'plan', request_id=sig_name)
    send(db, f'send-{sig_name}', 'send', request_id=sig_name, effect='overlay')
    send(db, f'recover-{sig_name}', 'reconcile', request_id=sig_name, effect='overlay')
    result = send(db, f'imp-{sig_name}', 'impression', request_id=sig_name,
                  sheet_set=sig_name, pigment='black')
    assert result['status'] == 'impressed', result
    return result['run']


def stage(bindery, press_path, db, name, leaves, *, edition=1):
    run = print_signature(db, name, leaves, edition=edition)
    bindery.rack.stage(name, press_path, run, leaves)
    return run


class WholeSignatureOrientationTest(unittest.TestCase):
    def test_whole_turn_is_reverse_leaf_order_plus_per_leaf_side_swap(self):
        self.assertEqual(orient_whole_signature(O_LEAVES, False), O_LEAVES)
        # I whole-turned: [[p6,p5],[p4,p3]] -> reverse leaves then flip each
        self.assertEqual(orient_whole_signature(I_LEAVES, True),
                         [['p3', 'p4'], ['p5', 'p6']])
        # The forbidden transform flips every leaf in place but keeps order.
        per_leaf_only = [leaf[::-1] for leaf in I_LEAVES]
        self.assertEqual(per_leaf_only, [['p5', 'p6'], ['p3', 'p4']])
        self.assertNotEqual(orient_whole_signature(I_LEAVES, True), per_leaf_only)

    def test_interleave_reading_needs_forward_o_and_whole_turned_i(self):
        o_forward = orient_whole_signature(O_LEAVES, False)
        i_turned = orient_whole_signature(I_LEAVES, True)
        i_raw = orient_whole_signature(I_LEAVES, False)
        self.assertEqual(arranged_reading(o_forward, i_turned, 'nest'), NEST_READING)
        # Not turning I fails.
        self.assertNotEqual(arranged_reading(o_forward, i_raw, 'nest'), NEST_READING)
        # Only flipping the two leaves' front/back while keeping leaf order fails.
        self.assertNotEqual(
            arranged_reading(o_forward, [leaf[::-1] for leaf in I_LEAVES], 'nest'),
            NEST_READING)

    def test_series_reading_reads_o_then_whole_turned_i(self):
        o_forward = orient_whole_signature(O_LEAVES, False)
        i_turned = orient_whole_signature(I_LEAVES, True)
        self.assertEqual(arranged_reading(o_forward, i_turned, 'series'),
                         SERIES_READING)


class AdmissionSelectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.press_path, self.press = make_press(self.root)
        self.addCleanup(lambda: self.press.close())
        self.rack_path = self.root / 'rack.sqlite'
        self.bindery = Bindery(self.rack_path)

    def test_precheck_admits_o_forward_i_turned_without_consuming_and_fulfill_ships(self):
        stage(self.bindery, self.press_path, self.press, 'O', O_LEAVES)
        stage(self.bindery, self.press_path, self.press, 'I', I_LEAVES)
        order = BindingOrder('atlas-album', NEST_READING, 'nest',
                             approved_by='print-office')

        plan = self.bindery.precheck(order)
        self.assertEqual(plan['status'], 'admitted')
        self.assertEqual(plan['outer'], ['O', False])
        self.assertEqual(plan['inner'], ['I', True])
        self.assertEqual(plan['reading'], NEST_READING)
        self.assertEqual([row['name'] for row in self.bindery.rack.claimable()], ['I', 'O'])
        self.assertEqual(self.bindery.rack.count_on_rack(), 2)
        # The admit alias returns the same read-only decision.
        self.assertEqual(self.bindery.admit(order)['outer'], ['O', False])
        self.assertTrue(self.bindery.can_fulfill(order))
        # A pre-check writes no commitment and consumes no original.
        self.assertEqual(self.bindery.orders(), [])
        self.assertEqual(self.bindery.rack.available(), {'O': O_LEAVES, 'I': I_LEAVES})

        shipped = self.bindery.fulfill(order)
        self.assertEqual(shipped['reading'], NEST_READING)
        self.assertEqual([entry[:2] for entry in shipped['signatures']],
                         [['O', False], ['I', True]])
        self.assertEqual(self.bindery.rack.available(), {})
        self.assertEqual(self.bindery.rack.get('O')['used'], 1)
        self.assertEqual(self.bindery.rack.get('I')['used'], 1)

        # Cold reopen: the finished album is retrievable by its original number
        # with exactly the stored reading and physical print-run identities.
        reopened = Bindery(self.rack_path)
        stored = reopened.bound('atlas-album')
        self.assertIsNotNone(stored)
        self.assertEqual(stored['reading'], NEST_READING)
        self.assertEqual(stored['signatures'], shipped['signatures'])
        self.assertEqual(reopened.bound('atlas-album')['arrangement'], 'nest')

    def test_j_with_same_page_set_has_no_legal_interleave_direction(self):
        stage(self.bindery, self.press_path, self.press, 'O', O_LEAVES)
        # J is an independent receipt-backed run with the same pages as I.
        stage(self.bindery, self.press_path, self.press, 'J', J_LEAVES, edition=3)

        order = BindingOrder('j-album', NEST_READING, 'nest')
        with self.assertRaisesRegex(ContractError, 'no legal whole-signature'):
            self.bindery.precheck(order)
        self.assertFalse(self.bindery.can_fulfill(order))

        # Every legal whole-direction pair, executed through the real bind
        # acceptance, is rejected; no failed attempt consumes an original.
        for turn_o in (False, True):
            for turn_j in (False, True):
                with self.assertRaises(ContractError):
                    self.bindery.bind(
                        f'j-try-{int(turn_o)}{int(turn_j)}',
                        ('O', turn_o), ('J', turn_j), 'nest', NEST_READING)
        self.assertEqual(set(self.bindery.rack.available()), {'O', 'J'})
        self.assertEqual(self.bindery.rack.count_on_rack(), 2)

        # The page set is complete but J is not the exchangeable physical I:
        # no orientation of J ever places p3..p6 in the interleaved slots.
        j_forward = orient_whole_signature(J_LEAVES, False)
        j_turned = orient_whole_signature(J_LEAVES, True)
        for j_direction in (j_forward, j_turned):
            for o_direction in (orient_whole_signature(O_LEAVES, False),
                                orient_whole_signature(O_LEAVES, True)):
                self.assertNotEqual(
                    arranged_reading(o_direction, j_direction, 'nest'), NEST_READING)


class ContentionTest(unittest.TestCase):
    """Two independently approved orders contest one identical physical set."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.press_path, self.press = make_press(self.root)
        self.addCleanup(lambda: self.press.close())
        # The same two real print runs are the shared initial material.
        self.run_o = print_signature(self.press, 'O', O_LEAVES)
        self.run_i = print_signature(self.press, 'I', I_LEAVES)
        self.nest_order = BindingOrder(
            'interleave-album', NEST_READING, 'nest', approved_by='print-office')
        self.series_order = BindingOrder(
            'sequential-manual', SERIES_READING, 'series',
            approved_by='binding-supervisor')

    def _identical_library(self, name):
        bindery = Bindery(self.root / f'{name}.sqlite')
        bindery.rack.stage('O', self.press_path, self.run_o, O_LEAVES)
        bindery.rack.stage('I', self.press_path, self.run_i, I_LEAVES)
        return bindery

    def test_precheck_both_then_two_identical_libraries_each_ship_one(self):
        # Library A: pre-check both qualified arrangements before any binding.
        library_a = self._identical_library('library-a')
        nest_plan = library_a.precheck(self.nest_order)
        series_plan = library_a.precheck(self.series_order)
        self.assertEqual((nest_plan['outer'], nest_plan['inner']),
                         (['O', False], ['I', True]))
        self.assertEqual(nest_plan['reading'], NEST_READING)
        self.assertEqual((series_plan['outer'], series_plan['inner']),
                         (['O', False], ['I', True]))
        self.assertEqual(series_plan['reading'], SERIES_READING)
        self.assertEqual(library_a.rack.count_on_rack(), 2)
        self.assertEqual(library_a.orders(), [])  # pre-checks consume nothing

        # The print-office interleave order ships first on A and occupies O/I.
        album = library_a.fulfill(self.nest_order)
        self.assertEqual(album['reading'], NEST_READING)
        self.assertEqual(album['arrangement'], 'nest')
        self.assertEqual(library_a.rack.available(), {})

        # The supervisor's qualified series reading must not borrow the
        # consumed originals on the same library.
        with self.assertRaisesRegex(ContractError, 'no legal whole-signature'):
            library_a.precheck(self.series_order)
        with self.assertRaises(ContractError):
            library_a.fulfill(self.series_order)
        with self.assertRaisesRegex(ContractError, 'signature is not available'):
            library_a.bind('manual-on-a', ('O', False), ('I', True),
                           'series', SERIES_READING)
        self.assertEqual(library_a.bound('interleave-album')['reading'], NEST_READING)
        self.assertIsNone(library_a.bound('sequential-manual'))

        # Library B starts from the same initial state and ships the series path.
        library_b = self._identical_library('library-b')
        self.assertEqual(library_b.precheck(self.nest_order)['reading'], NEST_READING)
        self.assertEqual(library_b.precheck(self.series_order)['reading'], SERIES_READING)
        manual = library_b.fulfill(self.series_order)
        self.assertEqual(manual['reading'], SERIES_READING)
        self.assertEqual(manual['arrangement'], 'series')
        self.assertEqual([entry[0] for entry in manual['signatures']], ['O', 'I'])
        self.assertEqual(library_b.rack.available(), {})

        # The interleave order cannot claim the same consumed set on B either.
        with self.assertRaisesRegex(ContractError, 'no legal whole-signature'):
            library_b.precheck(self.nest_order)
        with self.assertRaisesRegex(ContractError, 'signature is not available'):
            library_b.bind('album-on-b', ('O', False), ('I', True),
                           'nest', NEST_READING)
        self.assertEqual(library_b.bound('sequential-manual')['reading'],
                         SERIES_READING)
        self.assertIsNone(library_b.bound('interleave-album'))

    def test_only_the_orders_approved_arrangement_is_searched(self):
        library = self._identical_library('library-arrangements')
        # The nest order must not silently ship via series even though series
        # with the same orientations is itself a qualified reading for a
        # different target; the pinned arrangement is the only allowed method.
        nest = BindingOrder('nest-only', NEST_READING, 'nest')
        plan = library.precheck(nest)
        self.assertEqual(plan['arrangement'], 'nest')
        shipped = library.fulfill(nest)
        self.assertEqual(shipped['arrangement'], 'nest')
        # A series order with the manual target is a different commitment and
        # finds no live pair after the nest shipment.
        with self.assertRaises(ContractError):
            library.fulfill(self.series_order)


class PersistenceAndNewRunsTest(unittest.TestCase):
    def test_album_persists_after_intake_and_reopen_and_new_order_uses_live_runs(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        press_path, press = make_press(root)
        self.addCleanup(lambda: press.close())
        rack_path = root / 'rack.sqlite'
        rack = Bindery(rack_path)

        # Phase 1: the original O/I print runs are really received and the
        # interleave album is actually bound out.
        run_o = print_signature(press, 'O', O_LEAVES)
        rack.rack.stage('O', press_path, run_o, O_LEAVES)
        run_i = print_signature(press, 'I', I_LEAVES)
        rack.rack.stage('I', press_path, run_i, I_LEAVES)
        album_order = BindingOrder('album', NEST_READING, 'nest',
                                    approved_by='print-office')
        album = rack.fulfill(album_order)
        self.assertEqual(album['reading'], NEST_READING)
        album_record = {key: value for key, value in album.items() if key != 'commitment'}
        self.assertEqual(rack.rack.available(), {})

        # Phase 2: a later independent print run O2 with the same original
        # pages is legally received, then J enters the rack.
        run_o2 = print_signature(press, 'O2', O_LEAVES, edition=2)
        rack.rack.stage('O2', press_path, run_o2, O_LEAVES)
        run_j = print_signature(press, 'J', J_LEAVES, edition=3)
        rack.rack.stage('J', press_path, run_j, J_LEAVES)
        self.assertEqual(set(rack.rack.available()), {'O2', 'J'})

        # Cold open: a brand-new Bindery on the same database file.
        rack = Bindery(rack_path)
        stored_album = rack.bound('album')
        # The original album's original signatures are still retrievable by
        # their original number, with reading and physical print identities.
        self.assertEqual(stored_album, album_record)
        self.assertEqual([entry[0] for entry in stored_album['signatures']], ['O', 'I'])
        self.assertEqual(stored_album['reading'], NEST_READING)
        self.assertTrue(all(entry[2] for entry in stored_album['signatures']))
        # Only the newcomers are on the rack.
        self.assertEqual(set(rack.rack.available()), {'J', 'O2'})

        # The current-shift interleave order is the one current work order and
        # survives the reopen as a commitment.
        new_order = BindingOrder('shift-album', NEST_READING, 'nest',
                                 approved_by='print-office-shift')
        rack.commit_order(new_order)
        self.assertEqual(rack.current_order()['name'], 'shift-album')
        self.assertEqual(rack.current_order()['status'], 'committed')

        # O2 (page-identical to O) plus J cannot ship the interleave order in
        # any whole-signature direction.
        with self.assertRaisesRegex(ContractError, 'no legal whole-signature'):
            rack.precheck(new_order)
        with self.assertRaises(ContractError):
            rack.fulfill(name='shift-album')
        # The failed dispatch consumes nothing and keeps the order current.
        self.assertEqual(set(rack.rack.available()), {'J', 'O2'})
        self.assertEqual(rack.current_order()['status'], 'committed')
        with self.assertRaisesRegex(ContractError, 'reading order differs'):
            rack.bind('shift-misbind', ('O2', False), ('J', True), 'nest', NEST_READING)
        self.assertEqual(set(rack.rack.available()), {'J', 'O2'})

        # The open commitment and the refusal to ship it from O2/J survive
        # another cold open as well.
        rack = Bindery(rack_path)
        self.assertEqual(rack.current_order()['name'], 'shift-album')
        self.assertEqual(rack.current_order()['status'], 'committed')
        with self.assertRaisesRegex(ContractError, 'no legal whole-signature'):
            rack.precheck(new_order)
        self.assertEqual(set(rack.rack.available()), {'J', 'O2'})

        # Phase 3: another independent run marked like I (I2) is really
        # received; the committed new order can now ship from O2/I2.
        run_i2 = print_signature(press, 'I2', I_LEAVES, edition=2)
        rack.rack.stage('I2', press_path, run_i2, I_LEAVES)
        self.assertEqual(rack.rack.count_on_rack(), 3)
        plan = rack.precheck(new_order)
        self.assertEqual((plan['outer'], plan['inner']), (['O2', False], ['I2', True]))

        shipped = rack.fulfill(name='shift-album')
        self.assertEqual(shipped['reading'], NEST_READING)
        self.assertEqual([entry[:2] for entry in shipped['signatures']],
                         [['O2', False], ['I2', True]])
        self.assertEqual(rack.order_record('shift-album')['status'], 'fulfilled')
        self.assertIsNone(rack.current_order())

        # The old album record is unchanged and its O/I originals are still
        # occupied and unclaimable; only J remains on the rack.
        self.assertEqual(rack.bound('album'), album_record)
        self.assertEqual(set(rack.rack.available()), {'J'})
        with self.assertRaisesRegex(ContractError, 'signature is not available'):
            rack.bind('reuse-old-oi', ('O', False), ('I', True), 'nest', NEST_READING)
        with self.assertRaisesRegex(ContractError, 'signature is not available'):
            rack.bind('reuse-old-o-with-i2', ('O', False), ('I2', True),
                      'nest', NEST_READING)
        # The new album is itself retrievable after yet another cold open.
        reopened = Bindery(rack_path)
        self.assertEqual(reopened.bound('shift-album')['reading'], NEST_READING)
        self.assertEqual([entry[0] for entry in reopened.bound('shift-album')['signatures']],
                         ['O2', 'I2'])
        self.assertEqual(reopened.bound('album')['signatures'],
                         album_record['signatures'])


class RackAndOrderLimitsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.press_path, self.press = make_press(self.root)
        self.addCleanup(lambda: self.press.close())
        self.rack = Bindery(self.root / 'limit.sqlite')

    def _pages(self, index):
        base = index * 4
        return [[f'q{base + 1}', f'q{base + 2}'], [f'q{base + 3}', f'q{base + 4}']]

    def test_at_most_four_physical_signatures_on_rack(self):
        for index in range(4):
            name = f'R{index + 1}'
            stage(self.rack, self.press_path, self.press, name, self._pages(index))
        self.assertEqual(self.rack.rack.count_on_rack(), 4)
        with self.assertRaisesRegex(ContractError, 'at most 4 physical signatures'):
            stage(self.rack, self.press_path, self.press, 'R5', self._pages(4))
        self.assertEqual(self.rack.rack.count_on_rack(), 4)
        self.assertIsNone(self.rack.rack.get('R5'))

    def test_one_current_work_order_at_a_time(self):
        order_a = BindingOrder('job-a', NEST_READING, 'nest', approved_by='office')
        record_a = self.rack.commit_order(order_a)
        self.assertEqual(record_a['status'], 'committed')
        self.assertEqual(self.rack.current_order()['name'], 'job-a')

        order_b = BindingOrder('job-b', SERIES_READING, 'series',
                                approved_by='supervisor')
        with self.assertRaisesRegex(ContractError, 'current work order'):
            self.rack.commit_order(order_b)
        # Re-committing the same original number is the same commitment.
        self.assertEqual(self.rack.commit_order(order_a)['name'], 'job-a')
        self.assertEqual([order['name'] for order in self.rack.orders()], ['job-a'])

        # After the current order is fulfilled the slot is free for a new one.
        stage(self.rack, self.press_path, self.press, 'O', O_LEAVES)
        stage(self.rack, self.press_path, self.press, 'I', I_LEAVES)
        shipped = self.rack.fulfill(name='job-a')
        self.assertEqual(shipped['reading'], NEST_READING)
        self.assertIsNone(self.rack.current_order())
        self.assertEqual(self.rack.commit_order(order_b)['status'], 'committed')
        self.assertEqual(self.rack.current_order()['name'], 'job-b')

    def test_unknown_and_duplicate_physical_intake_are_rejected(self):
        with self.assertRaisesRegex(ContractError, 'unknown physical impression'):
            self.rack.rack.stage('Ghost', self.press_path, 'run-that-does-not-exist', O_LEAVES)
        stage(self.rack, self.press_path, self.press, 'O', O_LEAVES)
        # Reusing the same completed impression receipt for another signature
        # name is the same physical print run, not a second original.
        with self.assertRaisesRegex(ContractError, 'already staged'):
            self.rack.rack.stage('O-copy', self.press_path, 'imp-O', O_LEAVES)
        self.assertEqual(self.rack.rack.count_on_rack(), 1)
        self.assertIsNotNone(self.rack.rack.get('O'))
        self.assertIsNone(self.rack.rack.get('O-copy'))


if __name__ == '__main__':
    unittest.main()
