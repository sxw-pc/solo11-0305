import unittest

from effectdesk.engine import audit
import test_effectdesk


class ImpressionTest(unittest.TestCase):
    def setUp(self):
        self.case = test_effectdesk.EffectDeskTest()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    def test_impression_is_backed_by_receipt_and_is_applied_once(self):
        self.case.plan()
        self.case.simulator("send", fault="lose_ack")
        args = {"request_id": "first", "sheet_set": "proof-stack", "pigment": "cyan"}
        self.assertEqual(self.case.do("unknown", "impression", **args)["status"], "overlay_unconfirmed")
        self.case.reconcile("recovered")
        self.assertEqual(self.case.do("paint", "impression", **args)["status"], "impressed")
        self.assertEqual(self.case.do("duplicate", "impression", **args)["status"], "already_impressed")
        self.case.reopen()
        state = self.case.do("inspect", "plate", tenant="blue", sheet_set="proof-stack")
        self.assertTrue(state["layers"])
        self.assertTrue(all(layer == [{"run": "paint", "pigment": "cyan"}] for layer in state["layers"].values()))
        self.assertTrue(audit(self.case.db)["verified"])
