import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from effectdesk.develop import Developer
from effectdesk.store import ContractError, connect
from test_effectdesk import send


class ExposureTest(unittest.TestCase):
    def test_single_pulse_updates_both_negatives_and_development_freezes_result(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            press, darkroom = root / 'press.sqlite', root / 'darkroom.sqlite'
            desk = Developer(darkroom)
            with closing(connect(press)) as db:
                send(db, 'contract', 'contract', operation='atlas', revision=1, scope='darkroom', ttl=10,
                     effects={'overlay': 'required'}, aliases={})
                for edition, name in enumerate(('X', 'Y'), 1):
                    send(db, name, 'submit', tenant='blue', operation='atlas', client_key=name,
                         body={'artifact': 'Atlas', 'edition': edition, 'sheets': ['p1', 'p2']})
                    send(db, 'plan-' + name, 'plan', request_id=name)
                    send(db, 'send-' + name, 'send', request_id=name, effect='overlay')
                    send(db, 'recover-' + name, 'reconcile', request_id=name, effect='overlay')
                    self.assertEqual('impressed', send(db, 'run-' + name, 'impression', request_id=name,
                                                      sheet_set=name, pigment='cyan')['status'])
                    desk.platen.mount(name, press, 'run-' + name, ['p1', 'p2'])
            desk.platen.configure('C', {'X': [2, 0], 'Y': [1, 0]})
            self.assertEqual({'X': [2, 0], 'Y': [1, 0]}, desk.platen.pulse('C'))
            desk.platen.configure('D', {'X': [0, 2], 'Y': [0, 1]})
            desk.platen.pulse('D')
            target = [[2, 2], [2, 2]]
            with self.assertRaisesRegex(ContractError, 'outside exposure'):
                desk.develop('sample-Y', 'Y', target)
            issued = desk.develop('sample-X', 'X', target)
            cold = Developer(darkroom)
            with self.assertRaisesRegex(ContractError, 'already spent'):
                cold.platen.pulse('C')
            cold.platen.configure('E', {'X': [5, 5], 'Y': [1, 1]})
            self.assertEqual({'Y': [2, 2]}, cold.platen.pulse('E'))
            self.assertEqual([2, 2], cold.develop('sample-Y', 'Y', target)['doses'])
            self.assertEqual(issued, cold.completed('sample-X'))
