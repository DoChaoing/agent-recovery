import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from demo import matrix, ticket_count
from recovery import create_ticket, parse_call, run


ROOT = Path(__file__).parent
CALL = json.loads((ROOT / "tool-call.json").read_text())


def arguments(args):
    return dict(CALL, function=dict(CALL["function"], arguments=json.dumps(args)))


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Path(tmp.name)

    def test_all_crash_windows(self):
        actual = matrix()
        self.assertEqual(actual, json.loads((ROOT / "results.json").read_text()))
        self.assertEqual(len(actual), 4)
        for point, policies in actual.items():
            self.assertEqual(set(policies), {"keyed", "manual", "blind"})
            for mode, record in policies.items():
                with self.subTest(point=point, mode=mode):
                    uncertain = point in ("committed", "dispatching")
                    review = mode == "manual" and uncertain
                    self.assertEqual(record["before"] == "dispatching", uncertain)
                    self.assertEqual(record["after"], "review" if review else "done")
                    self.assertEqual(record["tickets_before"], int(point in ("committed", "recorded")))
                    expected = 1
                    if mode == "blind" and point == "committed":
                        expected = 2
                    if review and point == "dispatching":
                        expected = 0
                    self.assertEqual(record["tickets_after"], expected)
                    self.assertEqual(record["ticket"], None if review else expected)

    def test_replanning_and_new_intent(self):
        first = run(self.store, "a", "1", call=CALL)
        self.assertEqual(first, run(self.store, "a", "1", call=dict(CALL, id="changed")))
        self.assertEqual(run(self.store, "a", "2", call=CALL)["ticket"], 2)
        self.assertEqual(run(self.store, "b", "1", call=CALL)["ticket"], 3)

    def test_operation_is_immutable(self):
        run(self.store, "a", "1", call=CALL)
        with self.assertRaises(ValueError):
            run(self.store, "a", "1", call=arguments({"title": "different"}))
        with self.assertRaises(ValueError):
            run(self.store, "a", "1", mode="blind")
        with self.assertRaises(ValueError):
            create_ticket(self.store, "a", "1", "different")
        self.assertEqual(ticket_count(self.store), 1)

    def test_reject_untrusted_fields(self):
        for args in ({"title": ""}, {"title": 1}, {"title": "x", "op": "1"},
                     {"title": "x", "tenant": "other"}, {}, [], {"title": " "},
                     {"title": "x" * 201}):
            with self.assertRaises(ValueError):
                parse_call(arguments(args))
        with self.assertRaises(ValueError):
            parse_call(dict(CALL, function=dict(CALL["function"], name="delete_ticket")))

    def test_unknown_id_cannot_create_work(self):
        with self.assertRaises(ValueError):
            run(self.store, "a", "missing")
        self.assertEqual(ticket_count(self.store), 0)

    def test_eight_executors(self):
        cmd = [sys.executable, str(ROOT / "recovery.py"), "start",
               "--store", str(self.store), "--op", "same"]
        workers = [subprocess.Popen(cmd, stdout=subprocess.PIPE) for _ in range(8)]
        for worker in workers:
            stdout, _ = worker.communicate(timeout=30)
            self.assertEqual(worker.returncode, 0)
            self.assertEqual(json.loads(stdout)["ticket"], 1)
        self.assertEqual(ticket_count(self.store), 1)


if __name__ == "__main__":
    unittest.main()
