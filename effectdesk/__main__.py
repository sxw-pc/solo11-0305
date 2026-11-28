import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from . import effects
from .engine import apply, audit, load
from .store import ContractError, connect, snapshot


def main(argv=None):
    parser = argparse.ArgumentParser(description="Receipt-backed idempotent artifact requests")
    parser.add_argument("--db", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("identity", "effects", "responses", "impressions"):
        command = commands.add_parser(name)
        command.add_argument("id")
        command.add_argument("operation", choices={
            "identity": ("contract", "submit"), "effects": ("plan", "send", "reconcile"),
            "responses": ("profile", "respond", "advance", "retire"),
            "impressions": ("impression", "plate"),
        }[name])
        command.add_argument("args", help="JSON object with operation arguments")
    commands.add_parser("demo")
    commands.add_parser("audit")
    commands.add_parser("snapshot")
    import_cmd = commands.add_parser("load")
    import_cmd.add_argument("file")
    inspect_cmd = commands.add_parser("inspect")
    inspect_cmd.add_argument("request")
    args = parser.parse_args(argv)
    try:
        with closing(connect(args.db)) as db:
            match args.command:
                case "demo":
                    fixture = Path(__file__).parent.parent / "fixtures" / "atlas.jsonl"
                    result = load(db, fixture)
                case "load":
                    result = load(db, args.file)
                case "audit":
                    result = audit(db)
                case "snapshot":
                    result = snapshot(db)
                case "inspect":
                    result = effects.inspect(db, args.request)
                case _:
                    raw = ('{"id":' + json.dumps(args.id) + ',"op":' + json.dumps(args.operation)
                           + ',"args":' + args.args + '}')
                    result = apply(db, raw)
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 1 if args.command == "audit" and not result["verified"] else 0
    except (ContractError, json.JSONDecodeError, sqlite3.Error, OSError) as error:
        parser.exit(2, f"effectdesk: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
