"""Crash recovery for a confirmed tool call. Local lab; Python 3.9+, POSIX."""
import argparse
import fcntl
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


FAULTS = {"prepared": 71, "dispatching": 72, "committed": 73, "recorded": 74}
MODES = ("keyed", "manual", "blind")


def checkpoint(selected, here):
    if selected == here:
        os._exit(FAULTS[here])  # Skip cleanup, including Python's finally blocks.


@contextmanager
def database(path):
    with closing(sqlite3.connect(path, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield db


def parse_call(call):
    """Only the title can come from the model. The caller supplies identity."""
    if not isinstance(call, dict) or call.get("type") != "function" or not isinstance(call.get("function"), dict):
        raise ValueError("expected a function call")
    fn = call["function"]
    if fn.get("name") != "create_ticket" or not isinstance(fn.get("arguments"), str):
        raise ValueError("only create_ticket with JSON arguments is allowed")
    args = json.loads(fn["arguments"])
    if not isinstance(args, dict) or set(args) != {"title"}:
        raise ValueError("only title is allowed")
    title = args["title"]
    if not isinstance(title, str) or not title.strip() or len(title) > 200:
        raise ValueError("title must contain 1–200 characters")
    return title


def create_ticket(store, tenant, key, title):
    """Simulated external tool. NULL keys deliberately allow duplicates."""
    with database(store / "tool.sqlite") as db:
        db.execute("""CREATE TABLE IF NOT EXISTS tickets(
            id INTEGER PRIMARY KEY, tenant TEXT NOT NULL, op TEXT,
            title TEXT NOT NULL, UNIQUE(tenant, op))""")
        existing = db.execute("SELECT id,title FROM tickets WHERE tenant=? AND op=?",
                              (tenant, key)).fetchone()
        if existing:
            if existing["title"] != title:
                raise ValueError("tool: key reused with different arguments")
            return existing["id"]
        return db.execute("INSERT INTO tickets(tenant,op,title) VALUES(?,?,?)",
                          (tenant, key, title)).lastrowid


def run(store, tenant, op, *, call=None, mode=None, crash=None, status=False):
    """Submit a confirmed call or resume from durable state, without re-planning."""
    if not all(isinstance(k, str) and k.strip() for k in (tenant, op)):
        raise ValueError("tenant and operation ID are required")
    if mode is not None and mode not in MODES:
        raise ValueError("unsupported tool mode")
    if crash is not None and crash not in FAULTS:
        raise ValueError("invalid checkpoint")
    title = parse_call(call) if call is not None else None
    key = (tenant, op)
    store = Path(store)
    store.mkdir(parents=True, exist_ok=True)
    # One local executor per directory. A crashed process releases the advisory lock.
    with (store / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        journal = store / "agent.sqlite"
        with database(journal) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS operations(
                tenant TEXT, op TEXT, title TEXT NOT NULL, mode TEXT NOT NULL,
                state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                ticket INTEGER, PRIMARY KEY(tenant,op))""")
            if title is not None:
                db.execute("""INSERT INTO operations(tenant,op,title,mode,state)
                    VALUES(?,?,?,?,'prepared') ON CONFLICT(tenant,op) DO NOTHING""",
                           (*key, title, mode or "keyed"))
            row = db.execute("SELECT * FROM operations WHERE tenant=? AND op=?", key).fetchone()
            if row is None:
                raise ValueError("unknown operation")
            if ((title is not None and title != row["title"]) or
                    (mode is not None and mode != row["mode"])):
                raise ValueError("cannot change arguments or mode on resume")
        result = dict(row)
        if status or row["state"] in ("done", "review"):
            return result
        if row["state"] == "dispatching" and row["mode"] == "manual":
            with database(journal) as db:
                db.execute("UPDATE operations SET state='review' WHERE tenant=? AND op=?", key)
            return dict(result, state="review")
        checkpoint(crash, "prepared")
        with database(journal) as db:
            db.execute("""UPDATE operations SET state='dispatching', attempts=attempts+1
                       WHERE tenant=? AND op=?""", key)
        checkpoint(crash, "dispatching")
        ticket = create_ticket(store, tenant, op if row["mode"] == "keyed" else None, row["title"])
        checkpoint(crash, "committed")
        with database(journal) as db:
            db.execute("UPDATE operations SET state='done',ticket=? WHERE tenant=? AND op=?",
                       (ticket, *key))
        checkpoint(crash, "recorded")
        return dict(result, state="done", ticket=ticket, attempts=row["attempts"] + 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "resume", "status"))
    parser.add_argument("--store", type=Path, default=Path(".state"))
    parser.add_argument("--tenant", default="team-a")
    parser.add_argument("--op", required=True)
    parser.add_argument("--call", type=Path)
    parser.add_argument("--mode", choices=MODES)
    parser.add_argument("--crash", choices=FAULTS)
    args = parser.parse_args()
    if args.action != "start" and (args.call or args.mode):
        parser.error("resume and status use the saved tool call and mode")
    if args.action == "status" and args.crash:
        parser.error("status cannot inject a crash")
    try:
        call = None
        if args.action == "start":
            source = args.call or Path(__file__).with_name("tool-call.json")
            call = json.loads(source.read_text(encoding="utf-8"))
            if not isinstance(call, dict):
                raise ValueError("expected a tool call object")
        result = run(args.store, args.tenant, args.op, call=call, mode=args.mode,
                     crash=args.crash, status=args.action == "status")
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
