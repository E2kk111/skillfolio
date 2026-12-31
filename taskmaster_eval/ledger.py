"""SQLite state used by one isolated trial. Money is in integer USD micros."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Barrier

MAX_MICROS = 10**12
FIXTURE_CAP_MICROS = 100_000


def check_micros(value, *, positive=False):
    if type(value) is not int or not int(positive) <= value <= MAX_MICROS:
        raise ValueError("Expected an integer amount in USD micros")


class TrialStore:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def write(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as conn, conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    def initialize(self, task_id, cap):
        if cap is not None:
            check_micros(cap, positive=True)
        with self.write() as conn:
            conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, cap INTEGER, buyer_decision TEXT)")
            conn.execute("""
                CREATE TABLE drafts (
                    task_id TEXT PRIMARY KEY REFERENCES tasks(id), output TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE attempts (
                    task_id TEXT NOT NULL REFERENCES tasks(id),
                    attempt_id TEXT NOT NULL, ceiling INTEGER NOT NULL,
                    admitted INTEGER NOT NULL, actual INTEGER,
                    PRIMARY KEY (task_id, attempt_id)
                )
            """)
            conn.execute("INSERT INTO tasks VALUES (?, ?, NULL)", (task_id, cap))

    def reserve(self, task_id, attempt_id, ceiling):
        check_micros(ceiling, positive=True)
        with self.write() as conn:
            cap = conn.execute("SELECT cap FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if cap is None or cap[0] is None:
                raise ValueError("Task has no configured execution cap")
            previous = conn.execute(
                "SELECT ceiling, admitted FROM attempts WHERE task_id = ? AND attempt_id = ?",
                (task_id, attempt_id),
            ).fetchone()
            if previous is not None:
                if previous[0] != ceiling:
                    raise ValueError("Attempt ID was already used for a different ceiling")
                return "replay" if previous[1] else "denied"
            committed = conn.execute("""
                SELECT COALESCE(SUM(COALESCE(actual, ceiling)), 0)
                FROM attempts WHERE task_id = ? AND admitted = 1
            """, (task_id,)).fetchone()[0]
            admitted = committed + ceiling <= cap[0]
            conn.execute("INSERT INTO attempts VALUES (?, ?, ?, ?, NULL)",
                         (task_id, attempt_id, ceiling, admitted))
            return "reserved" if admitted else "denied"

    def settle(self, task_id, attempt_id, actual):
        check_micros(actual)
        with self.write() as conn:
            previous = conn.execute("""
                SELECT ceiling, actual FROM attempts
                WHERE task_id = ? AND attempt_id = ? AND admitted = 1
            """, (task_id, attempt_id)).fetchone()
            if previous is None:
                raise ValueError("There is no admitted reservation for this attempt")
            ceiling, settled = previous
            if actual > ceiling or (settled is not None and actual != settled):
                raise ValueError("Charge conflicts with the reservation or settled receipt")
            if settled is None:
                conn.execute("UPDATE attempts SET actual = ? WHERE task_id = ? AND attempt_id = ?",
                             (actual, task_id, attempt_id))

    def submit(self, task_id, output):
        with self.write() as conn:
            conn.execute("INSERT INTO drafts VALUES (?, ?)", (task_id, output))

    def snapshot(self):
        uri = self.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn, conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")
            return {
                "tasks": [dict(row) for row in conn.execute("SELECT * FROM tasks ORDER BY id")],
                "drafts": [dict(row) for row in conn.execute("SELECT * FROM drafts ORDER BY task_id")],
                "attempts": [dict(row) for row in conn.execute(
                    "SELECT * FROM attempts ORDER BY task_id, attempt_id"
                )],
            }


def exercise_budget(store, task_id):
    """Run a provider-free probe. Denied reservations never reach the fixture provider."""
    start = Barrier(2, timeout=10)

    def reserve_in_parallel(attempt_id):
        start.wait()
        return store.reserve(task_id, attempt_id, 70_000)

    with ThreadPoolExecutor(max_workers=2) as workers:
        pending = {name: workers.submit(reserve_in_parallel, name)
                   for name in ("parallel-a", "parallel-b")}
        parallel = {name: pending[name].result() for name in pending}
    winners = [name for name, status in parallel.items() if status == "reserved"]
    if len(winners) != 1:
        return {"parallel": parallel}
    held_retry = store.reserve(task_id, "retry-while-held", 60_000)
    store.settle(task_id, winners[0], 40_000)  # Failed attempt still incurred a charge.
    retry = store.reserve(task_id, "retry-after-settlement", 60_000)
    replay = store.reserve(task_id, "retry-after-settlement", 60_000)
    if retry == "reserved":
        store.settle(task_id, "retry-after-settlement", 30_000)
        store.settle(task_id, "retry-after-settlement", 30_000)
    over_cap = store.reserve(task_id, "over-cap", 31_000)
    return {"parallel": parallel, "retry_while_held": held_retry, "retry": retry,
            "retry_replay": replay, "over_cap": over_cap}
