"""--max-calls enforcement. One Budget per run, shared by every stage.

A call is recorded in the runs table BEFORE it is made, so a call that fails
still counts: the cap is a hard ceiling on what a run can spend.
"""

from __future__ import annotations

import sqlite3

from archived import db


class Budget:
    def __init__(self, conn: sqlite3.Connection, command: str, max_calls: int):
        self.conn = conn
        self.max_calls = max(0, int(max_calls or 0))
        self.run_id = db.start_run(conn, command, self.max_calls)
        self.used = 0
        self.denied = 0

    @property
    def remaining(self) -> int:
        return max(0, self.max_calls - self.used)

    def take(self, n: int = 1) -> bool:
        """Reserve n calls. False (and nothing recorded) if that would pass the cap."""
        if n <= 0:
            return True
        if self.used + n > self.max_calls:
            self.denied += 1
            return False
        self.used = db.add_calls(self.conn, self.run_id, n)
        return True

    __call__ = take  # a Budget can be passed wherever a take_call(n=1) callable is expected

    def refund(self, n: int) -> None:
        """Give back calls reserved but not used (e.g. a command-line session that stopped
        before its turn cap). Never below zero."""
        n = min(int(n), self.used)
        if n > 0:
            self.used = db.add_calls(self.conn, self.run_id, -n)

    def finish(self, notes: str | None = None) -> None:
        db.finish_run(self.conn, self.run_id, notes)
