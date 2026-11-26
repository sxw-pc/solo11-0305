import json

from .store import ContractError, clock, contract, dump, fingerprint, one, request, rows, token


def plan(db, event_id, request_id):
    target = request(db, request_id)
    if target["retired"]:
        return {"status": "retired"}
    existing = rows(db, "SELECT nonce,effect FROM intents WHERE request_id=? ORDER BY effect", request_id)
    if existing:
        return {"status": "already_planned", "intents": [dict(row) for row in existing]}
    if clock(db) >= target["expires"]:
        return {"status": "too_late_to_plan"}
    spec = contract(db, target["operation"], target["revision"])
    semantic = json.loads(target["semantic"])
    intents = []
    for effect in sorted(spec["effects"]):
        nonce = fingerprint([request_id, target["digest"], effect])
        db.execute("INSERT INTO intents VALUES (?,?,?,?,?,0)",
                   (nonce, request_id, effect, dump(semantic), "open"))
        intents.append({"nonce": nonce, "effect": effect})
    return {"status": "planned", "intents": intents}


def lookup(db, request_id, effect):
    request(db, request_id)
    intent = one(db, "SELECT * FROM intents WHERE request_id=? AND effect=?", request_id, token(effect))
    if intent is None:
        raise ContractError(f"effect {effect} has no durable intent")
    return intent


def simulate(db, event_id, request_id, effect, fault="ack"):
    """Commit remote truth. Recovering it changes middleware state in a later command."""
    if fault not in ("ack", "timeout_before", "lose_ack", "reject"):
        raise ContractError("unknown simulator fault")
    intent = lookup(db, request_id, effect)
    nonce = intent["nonce"]
    if request(db, request_id)["retired"]:
        return {"status": "retired"}
    terminal = one(db, "SELECT * FROM simulator_terminal WHERE nonce=?", nonce)
    attempt = (one(db, "SELECT MAX(attempt) FROM simulator_attempts WHERE nonce=?", nonce)[0] or 0) + 1
    body = json.loads(intent["payload"])
    if terminal:
        status = "duplicate_delivery"
    elif fault == "timeout_before":
        status = "remote_unknown"
    else:
        status = "remote_unknown" if fault == "lose_ack" else "remote_ack"
        outcome = "rejected" if fault == "reject" else "applied"
        result = ({"reason": "edition_forbidden"} if outcome == "rejected" else
                  {"artifact": body["artifact"], "edition": body["edition"],
                   "affected": body["sheets"], "reference": f"{effect}-{nonce[:12]}"})
        proof = fingerprint([nonce, outcome, result])
        db.execute("INSERT INTO simulator_terminal VALUES (?,?,?,?)",
                   (nonce, outcome, dump(result), proof))
        terminal = one(db, "SELECT * FROM simulator_terminal WHERE nonce=?", nonce)
    db.execute("INSERT INTO simulator_attempts VALUES (?,?,?)", (nonce, attempt, status))
    response = {"status": status, "attempt": attempt}
    if terminal and status != "remote_unknown":
        response["proof"] = terminal["receipt"]
    return response


def reconcile(db, event_id, request_id, effect, proof=None):
    intent = lookup(db, request_id, effect)
    nonce = intent["nonce"]
    if request(db, request_id)["retired"]:
        return {"status": "retired"}
    terminal = one(db, "SELECT * FROM simulator_terminal WHERE nonce=?", nonce)
    attempt = one(db, "SELECT MAX(attempt) FROM simulator_attempts WHERE nonce=?", nonce)[0] or 0
    if proof is not None and (terminal is None or token(proof) != terminal["receipt"]):
        return {"status": "wrong_receipt"}
    if terminal is None:
        db.execute("UPDATE intents SET status=?,last_attempt=? WHERE nonce=?",
                   ("retryable" if attempt else "open", attempt, nonce))
        return {"status": "retryable" if attempt else "not_dispatched"}
    db.execute("INSERT OR IGNORE INTO receipts VALUES (?,?,?,?)",
               (nonce, terminal["receipt"], terminal["outcome"], terminal["result"]))
    db.execute("UPDATE intents SET status=?,last_attempt=? WHERE nonce=?",
               (terminal["outcome"], attempt, nonce))
    return {"status": "receipt_" + terminal["outcome"], "proof": terminal["receipt"]}


def inspect(db, request_id):
    request(db, request_id)
    return [dict(row) for row in rows(db, """SELECT i.effect,i.status,i.last_attempt,r.receipt
                 FROM intents i LEFT JOIN receipts r USING(nonce)
                 WHERE request_id=? ORDER BY i.effect""", request_id)]
