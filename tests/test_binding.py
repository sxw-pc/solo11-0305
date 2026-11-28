import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from effectdesk.binding import Bindery
from effectdesk.store import ContractError, connect
from test_effectdesk import send


class BindingTest(unittest.TestCase):
    def test_turning_a_whole_signature_changes_real_bound_reading(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            press, rack = root / 'press.sqlite', root / 'rack.sqlite'
            bindings = Bindery(rack)
            with closing(connect(press)) as db:
                send(db, 'contract', 'contract', operation='atlas', revision=1, scope='bindery', ttl=10,
                     effects={'overlay': 'required'}, aliases={})
                for name, edition, leaves in [('outer', 1, [['p1', 'p2'], ['p7', 'p8']]),
                                                ('insert', 2, [['p6', 'p5'], ['p4', 'p3']])]:
                    send(db, name, 'submit', tenant='blue', operation='atlas', client_key=name,
                         body={'artifact': 'Atlas', 'edition': edition, 'sheets': sum(leaves, [])})
                    send(db, 'plan-' + name, 'plan', request_id=name)
                    send(db, 'send-' + name, 'send', request_id=name, effect='overlay')
                    send(db, 'recover-' + name, 'reconcile', request_id=name, effect='overlay')
                    self.assertEqual('impressed', send(db, 'run-' + name, 'impression', request_id=name,
                                                      sheet_set=name, pigment='black')['status'])
                    bindings.rack.stage(name, press, 'run-' + name, leaves)
            target = [f'p{n}' for n in range(1, 9)]
            with self.assertRaisesRegex(ContractError, 'reading order differs'):
                bindings.bind('sequential', ('outer', False), ('insert', False), 'nest', target)
            bound = bindings.bind('sequential', ('outer', False), ('insert', True), 'nest', target)
            self.assertEqual(target, bound['reading'])
            self.assertEqual(bound, Bindery(rack).bound('sequential'))
            self.assertEqual({}, Bindery(rack).rack.available())
