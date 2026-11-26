import re
import unicodedata

from .store import (ContractError, clock, contract, dump, fingerprint, number, one,
                    token)


SLUG = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
SUPPORTED_EFFECTS = {"overlay", "invalidate", "catalog", "notify"}


def identifier(value):
    normalized = unicodedata.normalize("NFKC", token(value)).strip().casefold()
    if not SLUG.fullmatch(normalized):
        raise ContractError(f"invalid artifact identifier {value!r}")
    return normalized


def install(db, event_id, operation, revision, scope, ttl, effects, aliases=None):
    token(operation)
    token(scope)
    number(revision, 1)
    number(ttl, 1)
    if not isinstance(effects, dict) or not effects or set(effects) - SUPPORTED_EFFECTS:
        raise ContractError("invalid effects")
    if any(value not in ("required", "advisory") for value in effects.values()) or "required" not in effects.values():
        raise ContractError("at least one effect must be required")
    aliases = {} if aliases is None else aliases
    if not isinstance(aliases, dict):
        raise ContractError("aliases must be an object")
    cleaned = {}
    for original, target in aliases.items():
        key, value = identifier(original), identifier(target)
        if key in cleaned and cleaned[key] != value:
            raise ContractError("normalization collides in alias table")
        cleaned[key] = value
    for key in cleaned:
        seen = set()
        current = key
        while current in cleaned:
            if current in seen:
                raise ContractError("artifact alias cycle")
            seen.add(current)
            current = cleaned[current]
    spec = {"scope": scope, "ttl": ttl, "effects": effects, "aliases": cleaned}
    old = one(db, "SELECT revision,spec FROM contracts WHERE operation=? ORDER BY revision DESC LIMIT 1",
              operation)
    if old and revision <= old[0]:
        return {"status": "revision_stale"}
    if revision != (old[0] + 1 if old else 1):
        return {"status": "revision_gap"}
    db.execute("INSERT INTO contracts VALUES (?,?,?)", (operation, revision, dump(spec)))
    return {"status": "contract_installed", "revision": revision}


def normalize(body, spec):
    if not isinstance(body, dict) or not {"artifact", "sheets", "edition"} <= body.keys():
        raise ContractError("artifact, sheets and edition are required")
    if set(body) - {"artifact", "sheets", "edition", "trace"}:
        raise ContractError("unknown request field")
    artifact = identifier(body["artifact"])
    while artifact in spec["aliases"]:
        artifact = spec["aliases"][artifact]
    sheets = body["sheets"]
    if not isinstance(sheets, list) or not 1 <= len(sheets) <= 128:
        raise ContractError("expected 1..128 sheets")
    if "trace" in body:
        token(body["trace"])
    return {"artifact": artifact, "sheets": sorted({identifier(x) for x in sheets}),
            "edition": number(body["edition"], 1)}


def signature(body, spec):
    return fingerprint({"scope": spec["scope"], "effects": spec["effects"],
                        "semantic": normalize(body, spec)})


def submit(db, event_id, tenant, operation, client_key, body):
    for value in (tenant, operation, client_key):
        token(value)
    claim = one(db, """SELECT r.* FROM claims c JOIN requests r USING(request_id)
                       WHERE c.tenant=? AND c.operation=? AND c.client_key=?""",
                tenant, operation, client_key)
    now = clock(db)
    if claim:
        if claim["retired"]:
            return {"status": "expired_key", "request": claim["request_id"]}
        pinned = contract(db, operation, claim["revision"])
        status = "key_conflict"
        if claim["digest"] == signature(body, pinned):
            status = "expiry_pending" if now >= claim["expires"] else "key_replay"
        return {"status": status, "request": claim["request_id"]}
    current = one(db, "SELECT MAX(revision) FROM contracts WHERE operation=?", operation)[0]
    if current is None:
        raise ContractError(f"unknown operation {operation}")
    spec = contract(db, operation, current)
    digest = signature(body, spec)
    match = one(db, "SELECT * FROM requests WHERE tenant=? AND operation=? AND digest=? AND retired=0",
                tenant, operation, digest)
    if match and now >= match["expires"]:
        return {"status": "expiry_pending", "request": match["request_id"]}
    request_id = match["request_id"] if match else event_id
    if match is None:
        db.execute("INSERT INTO requests VALUES (?,?,?,?,?,?,?,0)", (
            request_id, tenant, operation, current, digest, dump(normalize(body, spec)),
            now + spec["ttl"]))
    db.execute("INSERT INTO claims VALUES (?,?,?,?)", (tenant, operation, client_key, request_id))
    return {"status": "coalesced" if match else "accepted", "request": request_id,
            "revision": match["revision"] if match else current}
