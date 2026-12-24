"""Exercise a concurrent renewal, lost ownership and expiry behind a SQLite writer."""
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.errors import AppError
from app.execution.models import ExecutionRun
from app.execution.storage import check_current_lease, heartbeat


class LeaseTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        engine = create_engine("sqlite:///" + str(Path(directory.name) / "lease.sqlite3"))
        self.addCleanup(engine.dispose)
        ExecutionRun.__table__.create(engine)
        self.sessions = sessionmaker(engine)
        with self.sessions.begin() as session:
            session.add(ExecutionRun(run_id="run", tenant_id="t", workspace_id="s", principal_id="p",
                engine_key="e", dsl_hash="h", lease_owner="owner", lease_until=time.time() + 5))
        self.engine = engine

    def test_current_lease_after_authorization(self):
        with self.sessions() as reader:
            cached = reader.get(ExecutionRun, "run")
            with patch("app.execution.storage.SessionLocal", self.sessions):
                self.assertTrue(heartbeat("run", "owner"))
            with patch("app.execution.storage.time.time", return_value=cached.lease_until + 1):
                check_current_lease(reader, cached, "owner")
            with self.sessions.begin() as writer:
                writer.get(ExecutionRun, "run").lease_owner = "replacement"
            with self.assertRaises(AppError) as lost:
                check_current_lease(reader, cached, "owner")
            self.assertEqual(lost.exception.code, "LEASE_LOST")

    def test_expiry_during_write_lock(self):
        with self.sessions.begin() as session:
            session.get(ExecutionRun, "run").lease_until = time.time() + 0.6
        waiting = threading.Event()
        @event.listens_for(self.engine, "before_cursor_execute")
        def observe(_conn, _cursor, sql, *_):
            if sql.startswith("UPDATE execution_runs"):
                waiting.set()

        with patch("app.execution.storage.SessionLocal", self.sessions), ThreadPoolExecutor(1) as pool:
            with self.engine.connect() as blocker:
                blocker.exec_driver_sql("BEGIN IMMEDIATE")
                started = pool.submit(heartbeat, "run", "owner")
                self.assertTrue(waiting.wait(2))
                time.sleep(0.7)
                blocker.commit()
            self.assertFalse(started.result(timeout=3))


if __name__ == "__main__":
    unittest.main()
