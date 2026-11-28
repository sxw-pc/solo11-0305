import inspect
import json
import tempfile
from contextlib import closing
from pathlib import Path

from . import effects, identity, impressions, responses
from .store import ContractError, connect, dump, one, rows, snapshot, token, transaction


OPERATIONS = {
    "impression": impressions.impression, "plate": impressions.plate,
    "contract": identity.install, "submit": identity.submit,
    "plan": effects.plan, "send": effects.simulate, "reconcile": effects.reconcile,
    "profile": responses.profile, "respond": responses.respond,
    "advance": responses.advance, "retire": responses.retire,
}


def parse(raw):
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ContractError(f"duplicate JSON member {key}")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ContractError(f"invalid JSON value {value}")

    return json.loads(raw, object_pairs_hook=unique_pairs, parse_constant=invalid_constant)


def apply(db, raw):
    event = parse(raw)
    if not isinstance(event, dict) or set(event) != {"id", "op", "args"}:
        raise ContractError("event needs id, op and args")
    event_id = token(event["id"])
    action = OPERATIONS.get(token(event["op"]))
    if action is None or not isinstance(event["args"], dict):
        raise ContractError("unknown operation or invalid args")
    try:
        bound = inspect.signature(action).bind(db, event_id, **event["args"])
    except TypeError as error:
        raise ContractError(str(error)) from error
    with transaction(db):
        previous = one(db, "SELECT raw,result FROM journal WHERE event_id=?", event_id)
        if previous:
            if dump(parse(previous[0])) != dump(event):
                raise ContractError(f"event {event_id} already used for different input")
            return json.loads(previous[1])
        result = action(*bound.args, **bound.kwargs)
        db.execute("INSERT INTO journal(event_id,raw,result) VALUES (?,?,?)",
                   (event_id, raw, dump(result)))
    return result


def load(db, path):
    with Path(path).open(encoding="utf-8") as source:
        return [apply(db, line.rstrip("\n")) for line in source if line.strip()]


def audit(db):
    with transaction(db, read_only=True):
        history = rows(db, "SELECT raw,result FROM journal ORDER BY seq")
        reference = snapshot(db)
    with tempfile.TemporaryDirectory(prefix="effectdesk-audit-") as directory:
        with closing(connect(Path(directory) / "rebuild.sqlite")) as rebuilt:
            for index, (raw, result) in enumerate(history, 1):
                if dump(apply(rebuilt, raw)) != result:
                    return {"verified": False, "divergent_event": index}
            actual = snapshot(rebuilt)
    mismatches = sorted(name for name in reference.keys() | actual.keys()
                        if reference.get(name) != actual.get(name))
    return {"verified": not mismatches, "events": len(history), "mismatches": mismatches}
