import json

from .store import (ContractError, clock, contract, dump, fingerprint, number, one,
                    request, rows, token)


def profile(db, event_id, name, operation, revision, mode, publisher, audience, approved_by):
    for value in (name, operation, publisher, audience, approved_by):
        token(value)
    number(revision, 1)
    contract(db, operation, revision)
    if mode not in ("all_receipts", "provisional_receipt"):
        raise ContractError("unknown publication contract")
    if approved_by != audience or publisher == audience:
        return {"status": "approval_missing"}
    if one(db, "SELECT 1 FROM profiles WHERE profile=?", name):
        return {"status": "profile_exists"}
    db.execute("INSERT INTO profiles VALUES (?,?,?,?,?,?)",
               (name, operation, revision, mode, publisher, audience))
    return {"status": "profile_approved", "mode": mode}


def records(db, request_id):
    return rows(db, """SELECT i.effect,i.status,r.receipt,r.outcome,r.result
                        FROM intents i LEFT JOIN receipts r USING(nonce)
                        WHERE request_id=? ORDER BY effect""", request_id)


def respond(db, event_id, request_id, name, audience):
    target = request(db, request_id)
    selected = one(db, "SELECT * FROM profiles WHERE profile=?", token(name))
    if selected is None:
        raise ContractError("unknown response profile")
    if (selected["operation"], selected["revision"], selected["audience"]) != (
            target["operation"], target["revision"], token(audience)):
        return {"status": "profile_mismatch"}
    if target["retired"]:
        return {"status": "expired_response"}
    spec = contract(db, target["operation"], target["revision"])
    effects = {r["effect"]: r for r in records(db, request_id)}
    missing = sorted(name for name in spec["effects"]
                     if name not in effects or effects[name]["receipt"] is None)
    proven = {name: {"outcome": row["outcome"], "result": json.loads(row["result"]),
                     "receipt": row["receipt"]}
              for name, row in effects.items() if row["receipt"]}
    # Publication identity is derived from proof, independent of retries and transport outcomes.
    basis = fingerprint([request_id, name, [(n, r["receipt"]) for n, r in proven.items()]])
    existing = one(db, "SELECT response FROM publications WHERE request_id=? AND profile=? AND basis=?",
                   request_id, name, basis)
    if existing:
        return json.loads(existing[0])
    result = {"request": request_id, "basis": basis, "pending": missing}
    if missing and (selected["mode"] == "all_receipts" or not proven
                    or not any(row["outcome"] == "applied" for row in proven.values())):
        result["status"] = "withheld"
    else:
        required_rejected = any(spec["effects"][n] == "required" and row["outcome"] == "rejected"
                                for n, row in proven.items())
        result.update({"status": "provisional" if missing else (
            "required_effect_rejected" if required_rejected else "complete"),
            "effects": proven, "required_rejected": required_rejected})
    db.execute("INSERT INTO publications VALUES (?,?,?,?)", (request_id, name, basis, dump(result)))
    return result


def advance(db, event_id, tick):
    number(tick)
    if tick < clock(db):
        return {"status": "clock_regression", "tick": clock(db)}
    db.execute("UPDATE clock SET tick=?", (tick,))
    return {"status": "clock_advanced", "tick": tick}


def retire(db, event_id, request_id):
    target = request(db, request_id)
    if target["retired"]:
        return {"status": "already_retired"}
    now = clock(db)
    if now < target["expires"]:
        return {"status": "retention_active", "until": target["expires"]}
    evidence = records(db, request_id)
    pending = [r["effect"] for r in evidence if not r["receipt"]]
    if pending:
        return {"status": "recovery_required", "pending": pending}
    summary = fingerprint([(r["effect"], r["receipt"]) for r in evidence])
    db.execute("UPDATE requests SET retired=1,semantic=NULL WHERE request_id=?", (request_id,))
    db.execute("UPDATE intents SET payload='null' WHERE request_id=?", (request_id,))
    purged = db.execute("UPDATE publications SET response=NULL WHERE request_id=? AND response IS NOT NULL",
                        (request_id,)).rowcount
    db.execute("INSERT INTO retirements VALUES (?,?,?,?)", (request_id, now, summary, purged))
    return {"status": "retired", "purged": purged, "receipt_digest": summary}
