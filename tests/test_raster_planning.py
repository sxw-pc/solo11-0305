import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from effectdesk.raster_proof import RasterPress
from effectdesk.store import ContractError, connect
from test_effectdesk import send


class RasterPlanningTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.press, self.raster = root / 'press.sqlite', root / 'proof.sqlite'
        with closing(connect(self.press)) as db:
            send(db, 'contract', 'contract', operation='atlas', revision=1, scope='raster', ttl=10,
                 effects={'overlay': 'required'}, aliases={})
            send(db, 'job', 'submit', tenant='blue', operation='atlas', client_key='key',
                 body={'artifact': 'Atlas', 'edition': 1, 'sheets': ['p1', 'p2']})
            send(db, 'plan', 'plan', request_id='job')
            send(db, 'send', 'send', request_id='job', effect='overlay')
            send(db, 'recover', 'reconcile', request_id='job', effect='overlay')
            self.assertEqual('impressed', send(db, 'run', 'impression', request_id='job',
                                               sheet_set='stack', pigment='cyan')['status'])
        self.desk = RasterPress(self.raster)
        self.desk.drum.fit(1, {'a': 3, 'b': 5})
        self.order = {'original': [4, 4, 4, 4], 'tolerance': 1,
                      'windows': [[0, 2], [1, 2], [2, 2]]}

    def plan(self, desk=None):
        return (desk or self.desk).plan_row(**self.order)

    def deliver(self, name, marks, approver, page='p1', desk=None):
        return (desk or self.desk).deliver(name, self.press, 'run', page,
                                           **self.order, approver=approver, marks=marks)

    def proof_count(self):
        with closing(sqlite3.connect(self.raster)) as db:
            return db.execute('SELECT COUNT(*) FROM proofs').fetchone()[0]

    def test_overlapping_windows_share_actual_cells(self):
        plan = self.plan()
        self.assertEqual('planned', plan['status'])
        self.assertEqual(1, plan['drum'])
        self.assertEqual(['abab', 'baba'], [option['marks'] for option in plan['options']])
        self.assertEqual([[3, 5, 3, 5], [5, 3, 5, 3]],
                         [option['values'] for option in plan['options']])
        self.assertEqual(0, self.proof_count())  # 预案不生成校样

        # 全用 a 是合法硬件输出且每格都在误差内，但窗口不吻合，不能作为质量合格样
        raw = self.desk.print_row('raw-a', self.press, 'run', 'p1', 'aaaa')
        self.assertEqual([3, 3, 3, 3], raw['values'])
        with self.assertRaisesRegex(ContractError, 'window'):
            self.deliver('A', 'aaaa', '制版员')
        self.assertIsNone(self.desk.completed('A'))

        # 制版员批准首格较浅，实际印出 [3,5,3,5]
        left = self.deliver('L', 'abab', '制版员')
        self.assertEqual([3, 5, 3, 5], left['values'])
        self.assertEqual('制版员', left['approved_by'])
        self.assertEqual([8, 8, 8], [w['actual'] for w in left['verification']['windows']])
        # 评样员独立批准末格较浅，同一原稿与鼓实际印出 [5,3,5,3]
        right = self.deliver('R', 'baba', '评样员', page='p2')
        self.assertEqual([5, 3, 5, 3], right['values'])
        self.assertEqual('评样员', right['approved_by'])
        self.assertEqual(3, self.proof_count())

    def test_head_refuses_unknown_marks_and_overload(self):
        with self.assertRaisesRegex(ContractError, 'unknown drum mark'):
            self.desk.print_row('bad-mark', self.press, 'run', 'p1', 'acaa')
        with self.assertRaisesRegex(ContractError, 'overload'):
            self.desk.print_row('too-hot', self.press, 'run', 'p1', 'abba')
        self.assertIsNone(self.desk.completed('bad-mark'))
        self.assertIsNone(self.desk.completed('too-hot'))

        # 原稿总墨量相同不能代替实际安全及窗口验收
        with self.assertRaisesRegex(ContractError, 'window'):
            self.deliver('flat-total', 'baab', '评样员')  # 总墨 16 且安全，但中窗 6≠8
        with self.assertRaisesRegex(ContractError, 'overload'):
            self.deliver('hot-total', 'abba', '评样员')  # 总墨 16，但邻格 5+5 超负荷
        self.assertIsNone(self.desk.completed('flat-total'))
        self.assertIsNone(self.desk.completed('hot-total'))
        self.assertEqual(0, self.proof_count())
        self.assertEqual(['abab', 'baba'], [option['marks'] for option in self.plan()['options']])

    def test_recalibration_keeps_old_proof_and_new_delivery_uses_current_drum(self):
        left = self.deliver('L', 'abab', '制版员')
        self.desk.drum.fit(2, {'a': 2, 'b': 6, 'c': 4})
        reopened = RasterPress(self.raster)

        kept = reopened.completed('L')
        self.assertEqual(left, kept)
        self.assertEqual('abab', kept['marks'])
        self.assertEqual([3, 5, 3, 5], kept['values'])
        self.assertEqual(1, kept['drum'])

        # 再次委托同一四格色值、每格误差 1 的原稿，无需首末格浅
        self.assertEqual(['cccc'], [option['marks'] for option in self.plan(reopened)['options']])
        # 新单不得沿用旧码串
        with self.assertRaisesRegex(ContractError, 'tolerance'):
            self.deliver('L2', 'abab', '制版员', page='p2', desk=reopened)
        self.assertIsNone(reopened.completed('L2'))

        new = self.deliver('L2', 'cccc', '制版员', page='p2', desk=reopened)
        self.assertEqual([4, 4, 4, 4], new['values'])
        self.assertEqual(2, new['drum'])
        self.assertEqual([8, 8, 8], [w['actual'] for w in new['verification']['windows']])
        self.assertEqual(8, new['verification']['load'])

        again = RasterPress(self.raster)
        self.assertEqual(kept, again.completed('L'))
        self.assertEqual(new, again.completed('L2'))

    def test_unprintable_order_explains_and_signs_nothing(self):
        plan = self.desk.plan_row([9, 9], 1, [[0, 2]])  # 鼓上没有能落入误差的色阶
        self.assertEqual('no_feasible_marks', plan['status'])
        self.assertEqual([], plan['options'])
        plan = self.desk.plan_row([4, 4, 4], 1, [[0, 3]])  # {3,5} 在安全负荷下凑不出 12
        self.assertEqual('no_feasible_marks', plan['status'])
        self.assertEqual([], plan['options'])
        self.assertEqual(0, self.proof_count())  # 无实物签
        self.assertIsNone(self.desk.completed('nothing'))

    def test_windows_may_have_different_lengths(self):
        plan = self.desk.plan_row([4, 4, 4, 4], 1, [[0, 4], [1, 2]])
        self.assertEqual(['abab', 'baba'], [option['marks'] for option in plan['options']])
        plan = self.desk.plan_row([4, 4, 4, 4], 1, [[0, 4], [0, 2]])
        self.assertEqual(['abab', 'baab', 'baba'],
                         [option['marks'] for option in plan['options']])

    def test_row_and_window_limits(self):
        with self.assertRaisesRegex(ContractError, 'invalid original row'):
            self.desk.plan_row([4] * 9, 1, [])
        with self.assertRaisesRegex(ContractError, 'window'):
            self.desk.plan_row([4, 4], 1, [[1, 2]])
        with self.assertRaisesRegex(ContractError, 'invalid proof marks'):
            self.desk.print_row('long', self.press, 'run', 'p1', 'ababababa')
        with self.assertRaisesRegex(ContractError, 'work order'):
            self.deliver('short', 'ab', '制版员')
        self.assertEqual(0, self.proof_count())


if __name__ == '__main__':
    unittest.main()
