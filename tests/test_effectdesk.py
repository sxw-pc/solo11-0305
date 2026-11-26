import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

from effectdesk.engine import apply, audit, load
from effectdesk.store import ContractError, connect


FIXTURE = Path(__file__).parent.parent / "fixtures" / "atlas.jsonl"
BODY = {"artifact": "Harbor", "sheets": ["S2", "S1"], "edition": 3}


def send(db, uid, op, **args):
    return apply(db, json.dumps({"id": uid, "op": op, "args": args}))


class EffectDeskTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "unique.sqlite"
        self.assertFalse(self.path.exists())
        self.db = connect(self.path)
        self.addCleanup(lambda: self.db.close())
        self.contract()

    def do(self, uid, op, **args):
        return send(self.db, uid, op, **args)

    def contract(self, revision=1, **overrides):
        args = {"operation": "atlas", "revision": revision, "scope": "proof-atlas", "ttl": 10,
                "effects": {"overlay": "required", "notify": "advisory"},
                "aliases": {"dock": "harbor"}}
        return self.do(f"contract-{revision}", "contract", **(args | overrides))

    def request(self, uid="first", key="a", body=BODY, tenant="blue"):
        return self.do(uid, "submit", tenant=tenant, operation="atlas", client_key=key, body=body)

    def profile(self, name, mode, revision=1, approved=None):
        return self.do(f"profile-{name}", "profile", name=name, operation="atlas", revision=revision,
                       mode=mode, publisher="publisher", audience=name,
                       approved_by=name if approved is None else approved)

    def plan(self):
        self.request()
        return self.do("planned", "plan", request_id="first")

    def simulator(self, uid, effect="overlay", fault="ack"):
        return self.do(uid, "send", effect=effect, request_id="first", fault=fault)

    def reconcile(self, uid, effect="overlay", **overrides):
        return self.do(uid, "reconcile", effect=effect, request_id="first", **overrides)

    def response(self, uid, name="board", **overrides):
        return self.do(uid, "respond", **({"request_id": "first", "name": name, "audience": name} | overrides))

    def reopen(self):
        self.db.close()
        self.db = connect(self.path)

    def test_namespace_and_semantic_set(self):
        self.assertEqual(self.request()["status"], "accepted")
        varied = {"artifact": " ＤＯＣＫ ", "sheets": ["s1", "Ｓ２", "s1"], "edition": 3, "trace": "new"}
        self.assertEqual(self.request("join", "b", varied),
                         {"status": "coalesced", "request": "first", "revision": 1})
        self.assertEqual(self.request("isolated", "a", varied, "red")["status"], "accepted")
        self.assertEqual(self.request("conflict", "a", dict(BODY, edition=4))["status"], "key_conflict")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 2)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM claims").fetchone()[0], 3)

    def test_revision_pins_existing_key_but_changes_new_effect_contract(self):
        self.request(body=dict(BODY, artifact="dock"))
        self.assertEqual(self.contract(2, aliases={"dock": "pier"}, effects={"catalog": "required"})["status"],
                         "contract_installed")
        self.assertEqual(self.request("reuse", "a", dict(BODY, artifact="dock"))["status"], "key_replay")
        self.assertEqual(self.request("new", "b", dict(BODY, artifact="dock"))["revision"], 2)
        one = self.do("p1", "plan", request_id="first")
        two = self.do("p2", "plan", request_id="new")
        self.assertEqual([x["effect"] for x in one["intents"]], ["notify", "overlay"])
        self.assertEqual([x["effect"] for x in two["intents"]], ["catalog"])
        self.assertEqual(self.contract(4)["status"], "revision_gap")

    def test_compatible_revision_coalesces_but_has_pinned_profile(self):
        self.request()
        self.contract(2, ttl=99)
        self.profile("board", "all_receipts", revision=2)
        self.assertEqual(self.request("compat", "b")["revision"], 1)
        self.assertEqual(self.response("wrong")["status"], "profile_mismatch")
        self.assertEqual(self.db.execute("SELECT expires FROM requests").fetchone()[0], 10)

    def test_rejects_alias_cycle_and_event_mutation_atomically(self):
        with self.assertRaisesRegex(ContractError, "alias cycle"):
            self.contract(2, aliases={"a": "b", "b": "a"})
        self.assertEqual(self.request(), self.request())
        with self.assertRaisesRegex(ContractError, "different input"):
            self.request(body=dict(BODY, edition=4))
        with self.assertRaisesRegex(ContractError, "duplicate JSON"):
            apply(self.db, '{"id":"first","id":"different","op":"submit","args":{}}')
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM journal").fetchone()[0], 2)

    def test_parallel_keys_claim_one_identity(self):
        start = Barrier(5)

        def submit(index):
            with closing(connect(self.path)) as db:
                start.wait(timeout=10)
                return send(db, f"parallel-{index}", "submit", tenant="blue", operation="atlas",
                            client_key=str(index), body=BODY)

        with ThreadPoolExecutor(max_workers=5) as pool:
            outcomes = list(pool.map(submit, range(5)))
        self.assertEqual(sum(x["status"] == "accepted" for x in outcomes), 1)
        self.assertEqual(len({x["request"] for x in outcomes}), 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM claims").fetchone()[0], 5)
        self.assertTrue(audit(self.db)["verified"])

    def test_plan_is_stable_and_unplanned_effect_is_refused(self):
        self.request()
        with self.assertRaisesRegex(ContractError, "no durable intent"):
            self.simulator("early")
        first = self.plan()
        second = self.do("again", "plan", request_id="first")
        self.assertEqual(second, dict(first, status="already_planned"))
        with self.assertRaisesRegex(ContractError, "no durable intent"):
            self.simulator("unplanned", "catalog")

    def test_parallel_deliveries_commit_one_remote_terminal(self):
        self.plan()
        start = Barrier(4)

        def delivery(index):
            with closing(connect(self.path)) as db:
                start.wait(timeout=10)
                return send(db, f"delivery-{index}", "send", request_id="first", effect="overlay")

        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(delivery, range(4)))
        self.assertEqual(sum(r["status"] == "remote_ack" for r in outcomes), 1)
        self.assertEqual({r["attempt"] for r in outcomes}, {1, 2, 3, 4})
        self.assertEqual(len({r["proof"] for r in outcomes}), 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM simulator_terminal").fetchone()[0], 1)

    def test_timeout_before_commit_can_retry_and_foreign_proof_cannot_settle(self):
        self.plan()
        self.assertEqual(self.reconcile("early")["status"], "not_dispatched")
        self.assertEqual(self.simulator("timeout", fault="timeout_before")["status"], "remote_unknown")
        self.reopen()
        self.assertEqual(self.reconcile("lookup")["status"], "retryable")
        other = self.simulator("other", "notify")["proof"]
        self.assertEqual(self.reconcile("bad-proof", proof=other)["status"], "wrong_receipt")
        sent = self.simulator("retry")
        self.assertEqual(sent["attempt"], 2)
        self.assertEqual(self.reconcile("learn", proof=sent["proof"])["status"], "receipt_applied")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0], 1)

    def test_lost_ack_reopen_then_reconstruct(self):
        self.profile("board", "all_receipts")
        self.plan()
        self.assertEqual(self.request("listener", "b")["request"], "first")
        self.simulator("notify-reject", "notify", "reject")
        self.reconcile("notify-receipt", "notify")
        self.assertEqual(self.simulator("lost", fault="lose_ack"), {"attempt": 1, "status": "remote_unknown"})
        self.reopen()
        self.assertEqual(self.response("before")["status"], "withheld")
        duplicate = self.simulator("duplicate", fault="reject")
        self.assertEqual(duplicate["status"], "duplicate_delivery")
        self.reconcile("receipt", proof=duplicate["proof"])
        result = self.response("after")
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["effects"]["overlay"]["result"]["affected"], ["s1", "s2"])
        self.assertEqual(result["effects"]["notify"]["outcome"], "rejected")
        self.assertEqual(self.response("reconstruct"), result)
        self.assertTrue(audit(self.db)["verified"])

    def test_same_evidence_independently_approved_publication_contracts(self):
        self.assertEqual(self.profile("denied", "provisional_receipt", approved="publisher")["status"],
                         "approval_missing")
        self.profile("board", "all_receipts")
        self.profile("desk", "provisional_receipt")
        self.plan()
        self.assertEqual(self.response("unknown", name="desk")["status"], "withheld")
        self.simulator("overlay")
        self.reconcile("overlay-evidence")
        self.assertEqual(self.response("wrong-audience", audience="desk")["status"], "profile_mismatch")
        self.assertEqual(self.response("strict")["status"], "withheld")
        progressive = self.response("progressive", "desk")
        self.assertEqual(progressive["status"], "provisional")
        self.assertEqual(progressive["pending"], ["notify"])
        self.assertEqual(list(progressive["effects"]), ["overlay"])
        self.assertTrue(audit(self.db)["verified"])

    def test_required_rejection_is_visible_and_is_not_retried_into_success(self):
        self.profile("desk", "provisional_receipt")
        self.plan()
        self.simulator("deny", fault="reject")
        self.reconcile("denied")
        self.assertEqual(self.response("only-denial", "desk")["status"], "withheld")
        self.assertEqual(self.simulator("repeat")["status"], "duplicate_delivery")
        self.simulator("notice", "notify")
        self.reconcile("notice-evidence", "notify")
        self.assertEqual(self.response("final", "desk")["status"], "required_effect_rejected")

    def test_expiry_closes_payload_only_after_recovery_and_keeps_key_fenced(self):
        self.profile("board", "all_receipts")
        self.plan()
        self.assertEqual(self.do("premature", "retire", request_id="first")["status"], "retention_active")
        self.simulator("lost", fault="lose_ack")
        self.simulator("notice", "notify")
        self.reconcile("notice-evidence", "notify")
        self.response("pending-response")
        self.do("tick", "advance", tick=10)
        self.assertEqual(self.do("backwards", "advance", tick=9)["status"], "clock_regression")
        self.assertEqual(self.request("during", "b")["status"], "expiry_pending")
        self.assertEqual(self.do("blocked", "retire", request_id="first")["pending"], ["overlay"])
        self.reopen()
        self.reconcile("recover")
        self.assertEqual(self.response("final")["status"], "complete")
        self.assertEqual(self.do("retire", "retire", request_id="first")["purged"], 2)
        self.assertEqual(self.request("old", "a")["status"], "expired_key")
        self.assertEqual(self.request("rollover", "b")["request"], "rollover")
        self.assertEqual(self.response("old-profile")["status"], "expired_response")
        self.assertIsNone(self.db.execute("SELECT semantic FROM requests WHERE request_id='first'").fetchone()[0])
        self.assertTrue(audit(self.db)["verified"])

    def test_unplanned_expiry_cannot_create_effects(self):
        self.request()
        self.do("tick", "advance", tick=10)
        self.assertEqual(self.do("late", "plan", request_id="first")["status"], "too_late_to_plan")
        self.assertEqual(self.do("retire", "retire", request_id="first")["status"], "retired")

    def test_fresh_fixture_replay_and_tamper_detection(self):
        with closing(connect(Path(self.directory.name) / "fixture.sqlite")) as db:
            outputs = load(db, FIXTURE)
            self.assertEqual(outputs, load(db, FIXTURE))
            self.assertTrue({"withheld", "provisional", "recovery_required", "complete", "retired"} <=
                            {x["status"] for x in outputs})
            self.assertEqual(audit(db), {"verified": True, "events": 23, "mismatches": []})
            db.execute("UPDATE retirements SET purged=0")
            self.assertEqual(audit(db)["mismatches"], ["retirements"])

    def test_schema_version_is_fenced(self):
        other = Path(self.directory.name) / "foreign.sqlite"
        with closing(sqlite3.connect(other)) as db:
            db.execute("PRAGMA user_version=42")
        with self.assertRaisesRegex(ContractError, "unsupported database"):
            connect(other)


if __name__ == "__main__":
    unittest.main()
