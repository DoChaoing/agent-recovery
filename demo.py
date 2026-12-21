"""Run the complete crash matrix in disposable directories and print actual observations."""
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from recovery import FAULTS, MODES


def invoke(store, action, *options, exit_code=0):
    command = [sys.executable, str(Path(__file__).with_name("recovery.py")),
               action, "--store", str(store), "--op", "op-1", *options]
    child = subprocess.run(command, capture_output=True, text=True, timeout=20)
    if child.returncode != exit_code:
        raise RuntimeError(f"{action}: expected exit {exit_code}, got {child.returncode}: {child.stderr}")
    if not exit_code:
        return json.loads(child.stdout)


def ticket_count(store):
    path = store / "tool.sqlite"
    if not path.exists():
        return 0
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT count(*) FROM tickets").fetchone()[0]


def observe(point, mode):
    with TemporaryDirectory() as directory:
        store = Path(directory)
        invoke(store, "start", "--mode", mode, "--crash", point, exit_code=FAULTS[point])
        before = invoke(store, "status")
        count = ticket_count(store)
        after = invoke(store, "resume")
        final = ticket_count(store)
        if after != invoke(store, "resume") or final != ticket_count(store):
            raise RuntimeError("resuming a terminal operation changed the result")
        return {"exit": FAULTS[point], "before": before["state"], "tickets_before": count,
                "after": after["state"], "tickets_after": final,
                "attempts": after["attempts"], "ticket": after["ticket"]}


def matrix():
    return {point: {mode: observe(point, mode) for mode in MODES} for point in FAULTS}


if __name__ == "__main__":
    print(json.dumps(matrix(), indent=2))
