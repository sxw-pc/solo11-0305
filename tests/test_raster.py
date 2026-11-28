import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from effectdesk.raster_proof import RasterPress
from effectdesk.store import ContractError, connect
from test_effectdesk import send


class RasterTest(unittest.TestCase):
    def test_actual_tone_and_pair_load_change_after_drum_replacement(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            press, raster = root / 'press.sqlite', root / 'proof.sqlite'
            with closing(connect(press)) as db:
                send(db, 'contract', 'contract', operation='atlas', revision=1, scope='raster', ttl=10,
                     effects={'overlay': 'required'}, aliases={})
                send(db, 'job', 'submit', tenant='blue', operation='atlas', client_key='key',
                     body={'artifact': 'Atlas', 'edition': 1, 'sheets': ['p1', 'p2']})
                send(db, 'plan', 'plan', request_id='job')
                send(db, 'send', 'send', request_id='job', effect='overlay')
                send(db, 'recover', 'reconcile', request_id='job', effect='overlay')
                self.assertEqual('impressed', send(db, 'run', 'impression', request_id='job',
                                                  sheet_set='stack', pigment='cyan')['status'])
            desk = RasterPress(raster)
            desk.drum.fit(1, {'a': 3, 'b': 5})
            old = desk.print_row('old', press, 'run', 'p1', 'abab')
            self.assertEqual([3, 5, 3, 5], old['values'])
            with self.assertRaisesRegex(ContractError, 'overload'):
                desk.print_row('too-hot', press, 'run', 'p1', 'abba')
            desk.drum.fit(2, {'a': 2, 'b': 6, 'c': 4})
            cold = RasterPress(raster)
            self.assertEqual([4, 4, 4, 4], cold.print_row('new', press, 'run', 'p2', 'cccc')['values'])
            with self.assertRaisesRegex(ContractError, 'overload'):
                cold.print_row('too-hot', press, 'run', 'p2', 'bccb')
            self.assertEqual(old, cold.completed('old'))
