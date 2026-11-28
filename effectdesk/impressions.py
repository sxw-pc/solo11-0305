"""Record physical impression layers backed by local simulator receipts."""

import json

from . import responses
from .store import dump, one, request, rows, token


def impression(db, event_id, request_id, sheet_set, pigment):
    target = request(db, request_id)
    sheet_set, pigment = token(sheet_set), token(pigment)
    if target["retired"]:
        return {"status": "request_retired"}
    previous = one(db, "SELECT run FROM impression_runs WHERE request_id=?", request_id)
    if previous:
        return {"status": "already_impressed", "run": previous["run"]}
    overlay = next((row for row in responses.records(db, request_id) if row["effect"] == "overlay"), None)
    if overlay is None or overlay["outcome"] != "applied":
        return {"status": "overlay_unconfirmed"}
    output = json.loads(overlay["result"])
    pages = sorted(set(output["affected"]))
    db.execute("INSERT INTO impression_runs VALUES (NULL,?,?,?,?,?,?,?)",
               (event_id, target["tenant"], request_id, sheet_set, pigment, overlay["receipt"], dump(pages)))
    return {"status": "impressed", "run": event_id, "pigment": pigment, "pages": pages}


def plate(db, event_id, tenant, sheet_set):
    tenant, sheet_set = token(tenant), token(sheet_set)
    layers = {}
    for row in rows(db, "SELECT * FROM impression_runs WHERE tenant=? AND sheet_set=? ORDER BY seq",
                    tenant, sheet_set):
        for page in json.loads(row["pages"]):
            layers.setdefault(page, []).append({"run": row["run"], "pigment": row["pigment"]})
    return {"status": "plate_read", "sheet_set": sheet_set, "layers": layers}
