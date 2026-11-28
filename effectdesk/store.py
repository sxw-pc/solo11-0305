import hashlib
import json
import sqlite3
from contextlib import contextmanager


class ContractError(ValueError):
    """An invalid input that cannot enter the journal."""


def dump(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":"))


def fingerprint(value):
    return hashlib.sha256(dump(value).encode()).hexdigest()


def token(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 160:
        raise ContractError("expected a nonempty string of at most 160 characters")
    return value


def number(value, minimum=0):
    if type(value) is not int or not minimum <= value <= 10**12:
        raise ContractError(f"expected an integer in [{minimum}, 10^12]")
    return value


def rows(db, sql, *args):
    return db.execute(sql, args).fetchall()


def one(db, sql, *args):
    return db.execute(sql, args).fetchone()


SCHEMA = """
CREATE TABLE IF NOT EXISTS journal (
    seq INTEGER PRIMARY KEY, event_id TEXT UNIQUE NOT NULL, raw TEXT NOT NULL,
    result TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS contracts (
    operation TEXT NOT NULL, revision INTEGER NOT NULL, spec TEXT NOT NULL,
    PRIMARY KEY (operation, revision)
);
CREATE TABLE IF NOT EXISTS requests (
    request_id TEXT PRIMARY KEY, tenant TEXT NOT NULL, operation TEXT NOT NULL,
    revision INTEGER NOT NULL, digest TEXT NOT NULL, semantic TEXT,
    expires INTEGER NOT NULL, retired INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (operation, revision) REFERENCES contracts(operation, revision)
);
CREATE UNIQUE INDEX IF NOT EXISTS open_semantic ON requests(tenant,operation,digest)
    WHERE retired = 0;
CREATE TABLE IF NOT EXISTS claims (
    tenant TEXT NOT NULL, operation TEXT NOT NULL, client_key TEXT NOT NULL,
    request_id TEXT NOT NULL REFERENCES requests(request_id),
    PRIMARY KEY (tenant,operation,client_key)
);
CREATE TABLE IF NOT EXISTS intents (
    nonce TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES requests(request_id),
    effect TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL,
    last_attempt INTEGER NOT NULL DEFAULT 0, UNIQUE(request_id,effect)
);
CREATE TABLE IF NOT EXISTS simulator_attempts (
    nonce TEXT NOT NULL REFERENCES intents(nonce), attempt INTEGER NOT NULL,
    outcome TEXT NOT NULL, PRIMARY KEY(nonce,attempt)
);
CREATE TABLE IF NOT EXISTS simulator_terminal (
    nonce TEXT PRIMARY KEY REFERENCES intents(nonce), outcome TEXT NOT NULL,
    result TEXT NOT NULL, receipt TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS receipts (
    nonce TEXT PRIMARY KEY REFERENCES intents(nonce), receipt TEXT NOT NULL UNIQUE,
    outcome TEXT NOT NULL, result TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS profiles (
    profile TEXT PRIMARY KEY, operation TEXT NOT NULL, revision INTEGER NOT NULL,
    mode TEXT NOT NULL, publisher TEXT NOT NULL, audience TEXT NOT NULL,
    FOREIGN KEY(operation,revision) REFERENCES contracts(operation,revision)
);
CREATE TABLE IF NOT EXISTS publications (
    request_id TEXT NOT NULL REFERENCES requests(request_id),
    profile TEXT NOT NULL REFERENCES profiles(profile), basis TEXT NOT NULL,
    response TEXT, PRIMARY KEY(request_id,profile,basis)
);
CREATE TABLE IF NOT EXISTS retirements (
    request_id TEXT PRIMARY KEY REFERENCES requests(request_id),
    retired_at INTEGER NOT NULL, terminal_digest TEXT NOT NULL, purged INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS impression_runs (
    seq INTEGER PRIMARY KEY, run TEXT UNIQUE NOT NULL, tenant TEXT NOT NULL,
    request_id TEXT NOT NULL UNIQUE REFERENCES requests(request_id), sheet_set TEXT NOT NULL,
    pigment TEXT NOT NULL, receipt TEXT NOT NULL, pages TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS clock (slot INTEGER PRIMARY KEY CHECK(slot=1), tick INTEGER NOT NULL);
INSERT OR IGNORE INTO clock VALUES (1,0);
"""


def connect(path):
    db = sqlite3.connect(path, isolation_level=None, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version not in (0, 1, 2):
        db.close()
        raise ContractError(f"unsupported database version {version}")
    if version < 2:
        db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nPRAGMA user_version=2; COMMIT;")
    return db


@contextmanager
def transaction(db, *, read_only=False):
    db.execute("BEGIN" if read_only else "BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        db.rollback()
        raise
    else:
        db.commit()


def clock(db):
    return one(db, "SELECT tick FROM clock WHERE slot=1")[0]


def request(db, request_id):
    result = one(db, "SELECT * FROM requests WHERE request_id=?", token(request_id))
    if result is None:
        raise ContractError(f"unknown request {request_id}")
    return result


def contract(db, operation, revision):
    stored = one(db, "SELECT spec FROM contracts WHERE operation=? AND revision=?",
                 operation, revision)
    if stored is None:
        raise ContractError(f"unknown contract {operation}@{revision}")
    return json.loads(stored[0])


def snapshot(db):
    names = rows(db, "SELECT name FROM sqlite_schema WHERE type='table' AND name!='journal' ORDER BY name")
    return {name: sorted((dict(r) for r in rows(db, f'SELECT * FROM "{name}"')), key=dump)
            for (name,) in names}
