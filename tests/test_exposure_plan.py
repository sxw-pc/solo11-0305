import tempfile
import unittest
from contextlib import closing
from itertools import combinations
from pathlib import Path

from effectdesk.develop import Developer, LampPlan
from effectdesk.exposure import Platen
from effectdesk.store import ContractError, connect
from test_effectdesk import send


# Four one-time masks from the development order: (increment on X, increment on Y).
FOUR_MASKS = {
    'A': {'X': [1, 0], 'Y': [2, 0]},
    'B': {'X': [0, 1], 'Y': [0, 2]},
    'C': {'X': [2, 0], 'Y': [1, 0]},
    'D': {'X': [0, 2], 'Y': [0, 1]},
}
EXACTLY_TWO = [[2, 2], [2, 2]]


def build_press(press, names=('X', 'Y')):
    """Real impression runs, each backed by a confirmed overlay."""
    with closing(connect(press)) as db:
        send(db, 'contract', 'contract', operation='atlas', revision=1, scope='darkroom', ttl=10,
             effects={'overlay': 'required'}, aliases={})
        for edition, name in enumerate(names, 1):
            send(db, name, 'submit', tenant='blue', operation='atlas', client_key=name,
                 body={'artifact': 'Atlas', 'edition': edition, 'sheets': ['p1', 'p2']})
            send(db, 'plan-' + name, 'plan', request_id=name)
            send(db, 'send-' + name, 'send', request_id=name, effect='overlay')
            send(db, 'recover-' + name, 'reconcile', request_id=name, effect='overlay')
            status = send(db, 'run-' + name, 'impression', request_id=name,
                          sheet_set=name, pigment='cyan')['status']
            assert status == 'impressed'


def new_darkroom(root, masks=FOUR_MASKS, names=('X', 'Y'), press_names=None):
    press, darkroom = root / 'press.sqlite', root / 'darkroom.sqlite'
    build_press(press, press_names or names)
    desk = Developer(darkroom)
    for name in names:
        desk.platen.mount(name, press, 'run-' + name, ['p1', 'p2'])
    for mask, weights in masks.items():
        desk.platen.configure(mask, weights)
    return desk, darkroom


class ExposurePlanTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def test_single_c_flash_records_real_doses_on_both_plates_and_cannot_reflash(self):
        desk, darkroom = new_darkroom(self.root)
        # The pulse hits every undeveloped plate, not only the plate we plan to deliver.
        self.assertEqual({'X': [2, 0], 'Y': [1, 0]}, desk.platen.pulse('C'))
        self.assertEqual({'X': [2, 0], 'Y': [1, 0]}, desk.platen.readings())
        # Reopen with a fresh connection: the spent mask and doses are durable.
        cold = Developer(darkroom)
        with self.assertRaisesRegex(ContractError, 'already spent'):
            cold.platen.pulse('C')
        # Reconfiguring C's light profile is legal, but the flash itself cannot be repeated.
        cold.platen.configure('C', {'X': [5, 5], 'Y': [5, 5]})
        with self.assertRaisesRegex(ContractError, 'already spent'):
            cold.platen.pulse('C')
        # The original accumulated doses are untouched by the reconfiguration.
        self.assertEqual({'X': [2, 0], 'Y': [1, 0]}, cold.platen.readings())

    def test_after_c_neither_plate_delivers_after_d_only_x_signs_out(self):
        desk, _ = new_darkroom(self.root)
        desk.platen.pulse('C')
        self.assertFalse(desk.inspect('X', EXACTLY_TWO)['eligible'])
        self.assertFalse(desk.inspect('Y', EXACTLY_TWO)['eligible'])
        with self.assertRaisesRegex(ContractError, 'outside exposure'):
            desk.develop('work-x', 'X', EXACTLY_TWO)
        with self.assertRaisesRegex(ContractError, 'outside exposure'):
            desk.develop('work-y', 'Y', EXACTLY_TWO)

        desk.platen.pulse('D')
        self.assertEqual({'X': [2, 2], 'Y': [1, 1]}, desk.platen.readings())
        self.assertTrue(desk.inspect('X', EXACTLY_TWO)['eligible'])
        self.assertFalse(desk.inspect('Y', EXACTLY_TWO)['eligible'])
        receipt = desk.develop('work-x', 'X', EXACTLY_TWO)
        self.assertEqual([2, 2], receipt['doses'])
        with self.assertRaisesRegex(ContractError, 'outside exposure'):
            desk.develop('work-y', 'Y', EXACTLY_TWO)
        # A shipped negative leaves the rack and is no longer exposed by pulses.
        self.assertEqual({'Y': [1, 1]}, desk.platen.rack())
        self.assertIsNone(desk.completed('work-y'))
        self.assertEqual(receipt, desk.completed('work-x'))

    def test_per_cell_acceptance_rejects_a_3_1_sample_even_though_the_total_is_four(self):
        desk, _ = new_darkroom(self.root, press_names=('X', 'Y', 'Z'))
        # A fifth mask is permitted; the cabinet holds five profiles at most.
        desk.platen.configure('F', {'Z': [3, 1]})
        desk.platen.mount('Z', self.root / 'press.sqlite', 'run-Z', ['p1', 'p2'])
        desk.platen.pulse('F')
        self.assertEqual([3, 1], desk.platen.readings()['Z'])
        self.assertFalse(desk.inspect('Z', EXACTLY_TWO)['eligible'])
        with self.assertRaisesRegex(ContractError, 'outside exposure'):
            desk.develop('work-z', 'Z', EXACTLY_TWO)
        self.assertIsNone(desk.completed('work-z'))

    def test_no_subset_of_the_four_masks_can_deliver_both_orders_together(self):
        desk, _ = new_darkroom(self.root)
        delivered = set()
        for size in range(1, 5):
            for subset in combinations(sorted(FOUR_MASKS), size):
                plan = LampPlan(desk.platen, subset)
                if plan.feasible('X', EXACTLY_TWO):
                    delivered.add(('X', subset))
                if plan.feasible('Y', EXACTLY_TWO):
                    delivered.add(('Y', subset))
        self.assertEqual({('X', ('C', 'D')), ('Y', ('A', 'B'))}, delivered)
        self.assertFalse(any(x[0] == 'X' and y[0] == 'Y' and x[1] == y[1]
                             for x in delivered for y in delivered))

    def test_foreman_priority_x_consumes_c_and_d_signs_x_and_leaves_y_on_rack(self):
        desk, _ = new_darkroom(self.root)
        plan = LampPlan(desk.platen, ['C', 'D'])
        self.assertTrue(plan.feasible('X', EXACTLY_TWO))
        receipt = plan.execute(desk, 'work-x', 'X', EXACTLY_TWO)
        self.assertEqual([2, 2], receipt['doses'])
        self.assertTrue(desk.platen.profiles()['C']['spent'])
        self.assertTrue(desk.platen.profiles()['D']['spent'])
        self.assertFalse(desk.platen.profiles()['A']['spent'])
        self.assertFalse(desk.platen.profiles()['B']['spent'])
        self.assertEqual({'Y': [1, 1]}, desk.platen.rack())
        self.assertEqual([1, 1], desk.inspect('Y', EXACTLY_TWO)['doses'])
        self.assertIsNone(desk.completed('work-y'))

    def test_foreman_priority_y_consumes_a_and_b_signs_y_and_leaves_x_on_rack(self):
        # Executed from the same initial state as the priority-X run, independently.
        desk, _ = new_darkroom(self.root)
        plan = LampPlan(desk.platen, ['A', 'B'])
        self.assertTrue(plan.feasible('Y', EXACTLY_TWO))
        receipt = plan.execute(desk, 'work-y', 'Y', EXACTLY_TWO)
        self.assertEqual([2, 2], receipt['doses'])
        self.assertTrue(desk.platen.profiles()['A']['spent'])
        self.assertTrue(desk.platen.profiles()['B']['spent'])
        self.assertFalse(desk.platen.profiles()['C']['spent'])
        self.assertFalse(desk.platen.profiles()['D']['spent'])
        self.assertEqual({'X': [1, 1]}, desk.platen.rack())
        self.assertFalse(desk.inspect('X', EXACTLY_TWO)['eligible'])
        self.assertIsNone(desk.completed('work-x'))

    def test_rehearsal_spends_no_mask_writes_no_dose_and_issues_no_certificate(self):
        desk, _ = new_darkroom(self.root)
        plan = LampPlan(desk.platen, ['C', 'D'])
        self.assertEqual({'X': [2, 2], 'Y': [1, 1]}, plan.rehearsal())
        # The durable journal is exactly as mounted: nothing was spent or dosed.
        self.assertEqual({'X': [0, 0], 'Y': [0, 0]}, desk.platen.readings())
        self.assertTrue(all(not profile['spent'] for profile in desk.platen.profiles().values()))
        self.assertIsNone(desk.completed('work-x'))
        self.assertIsNone(desk.completed('work-y'))
        # A rehearsal refuses a spent mask too, so it can never promise an illegal flash.
        desk.platen.pulse('C')
        with self.assertRaisesRegex(ContractError, 'already spent'):
            plan.rehearsal()

    def test_new_mask_after_x_ships_completes_y_while_original_x_certificate_survives(self):
        desk, darkroom = new_darkroom(self.root)
        first = LampPlan(desk.platen, ['C', 'D']).execute(desk, 'work-x', 'X', EXACTLY_TWO)
        self.assertEqual([2, 2], first['doses'])

        # The foreman later authorizes one additional mask E.
        desk.platen.configure('E', {'X': [5, 5], 'Y': [1, 1]})
        # Reopen the library: spent masks, doses and the certificate must survive.
        cold = Developer(darkroom)
        self.assertEqual(first, cold.completed('work-x'))
        self.assertEqual({'Y': [1, 1]}, cold.platen.rack())
        # A real E flash cannot touch X, which has already left the rack.
        self.assertEqual({'Y': [2, 2]}, cold.platen.pulse('E'))
        second = cold.develop('work-y', 'Y', EXACTLY_TWO)
        self.assertEqual([2, 2], second['doses'])
        # The original X certificate and its frozen doses are preserved unchanged.
        self.assertEqual(first, cold.completed('work-x'))
        self.assertEqual([2, 2], cold.platen.readings()['X'])
        self.assertEqual({}, cold.platen.rack())

    def test_rack_holds_three_negatives_and_cabinet_holds_five_masks_at_most(self):
        desk, _ = new_darkroom(self.root, press_names=('X', 'Y', 'Z', 'W'))
        desk.platen.configure('E', {'X': [1, 1], 'Y': [1, 1]})
        with self.assertRaisesRegex(ContractError, 'five profiles'):
            desk.platen.configure('F', {'X': [1, 1]})
        # Reconfiguring an existing profile does not consume a cabinet slot.
        desk.platen.configure('E', {'X': [2, 2], 'Y': [0, 0]})

        desk.platen.mount('Z', self.root / 'press.sqlite', 'run-Z', ['p1', 'p2'])
        self.assertEqual(3, len(desk.platen.rack()))
        with self.assertRaisesRegex(ContractError, 'three negatives'):
            desk.platen.mount('W', self.root / 'press.sqlite', 'run-W', ['p1', 'p2'])
        # A pulse still reaches every undeveloped plate on the full rack.
        self.assertEqual({'X': [2, 2], 'Y': [0, 0], 'Z': [0, 0]}, desk.platen.pulse('E'))
        # Shipping one plate frees a rack slot for a new physical negative.
        desk.develop('work-x', 'X', EXACTLY_TWO)
        desk.platen.mount('W', self.root / 'press.sqlite', 'run-W', ['p1', 'p2'])
        self.assertEqual({'Y', 'Z', 'W'}, set(desk.platen.rack()))

    def test_preview_and_inspect_are_read_only_views_of_the_real_durable_state(self):
        desk, darkroom = new_darkroom(self.root)
        with self.assertRaisesRegex(ContractError, 'unknown lamp profile'):
            desk.platen.preview('Z')
        self.assertEqual({'X': [2, 0], 'Y': [1, 0]}, desk.platen.preview('C'))
        self.assertEqual({'X': [0, 0], 'Y': [0, 0]}, desk.platen.readings())
        self.assertFalse(desk.inspect('X', EXACTLY_TWO)['eligible'])
        with self.assertRaisesRegex(ContractError, 'negative unavailable'):
            desk.inspect('Q', EXACTLY_TWO)
        # Read-only views keep working after the database is reopened.
        cold = Developer(darkroom)
        self.assertEqual({'X': [2, 0], 'Y': [1, 0]}, cold.platen.preview('C'))
        self.assertEqual({'X': [0, 0], 'Y': [0, 0]}, cold.platen.readings())


if __name__ == '__main__':
    unittest.main()
