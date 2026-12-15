"""Simulate Timeweb on disk without SSH, Telegram, payments or a real service."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from scripts import timeweb_host as host


class DeployTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.live = root / "app"
        self.run = root / "run"
        self.backup = root / "backup"
        self.candidate = self.run / "candidate"
        self.current = root / "current.json"
        for folder in (self.live, self.candidate, self.backup / "app"):
            folder.mkdir(parents=True)
        for folder in (self.live, self.backup / "app"):
            (folder / "main.py").write_text("old")
        (self.candidate / "main.py").write_text("new")
        (self.candidate / "extra.py").write_text("added")
        self.old = {"main.py": host.blob(self.live / "main.py")}
        self.new = {p.name: host.blob(p) for p in self.candidate.iterdir()}
        self.current.write_text("before")
        (self.run / "target.json").write_text("after")
        self.enterContext(patch.multiple(host, APP=self.live, RUN=self.run, CURRENT=self.current))
        self.service = self.enterContext(patch.object(host, "call"))
        self.running = self.enterContext(patch.object(host, "running"))
        self.running.return_value = (1, "0", "test")

    def test_external_failure_restores_old_release_without_rewinding_data(self):
        data = self.live / "data"
        data.mkdir()
        (data / "bot.db").write_bytes(b"before")
        (self.live / ".env").write_text("kept")

        def failed_check(pid):
            host.compare(self.live, self.new)
            (data / "bot.db").write_bytes(b"new orders")
            raise TimeoutError()

        with self.assertRaises(TimeoutError):
            host.switch(sorted(self.new), self.old, self.new, self.backup, failed_check)
        self.assertIn("ROLLBACK_OK", (self.run / "status").read_text())
        self.assertEqual(self.running.call_count, 2)
        host.compare(self.live, self.old)
        self.assertFalse((self.live / "extra.py").exists())
        self.assertEqual(self.current.read_text(), "before")
        self.assertEqual((self.live / ".env").read_text(), "kept")
        self.assertEqual((data / "bot.db").read_bytes(), b"new orders")

    def test_success_and_drift_guard(self):
        host.switch(sorted(self.new), self.old, self.new, self.backup, lambda pid: None)
        host.compare(self.live, self.new)
        self.assertEqual(self.current.read_text(), "after")
        (self.live / "main.py").write_text("unexpected edit")
        with self.assertRaises(RuntimeError):
            host.compare(self.live, self.new)

    def test_wait_for_systemd_working_directory_only_during_startup(self):
        self.service.return_value = (
            "MainPID=123\nNRestarts=0\nInvocationID=abc\nActiveState=active\n"
            f"WorkingDirectory={self.live}"
        )
        with patch.object(host.time, "sleep") as pause:
            with patch.object(Path, "resolve", side_effect=[Path("/"), self.live, self.live]):
                self.assertEqual(host.active(starting=True), (123, "0", "abc"))
            pause.assert_called_once_with(0.1)
            with patch.object(Path, "resolve", return_value=Path("/")):
                with self.assertRaises(RuntimeError):
                    host.active()
                pause.assert_called_once_with(0.1)
                with self.assertRaises(RuntimeError):
                    host.active(starting=True)

    def test_manifest_scope(self):
        manifest = json.loads(Path("scripts/initial-timeweb.json").read_text())["files"]
        for path in manifest:
            self.assertRegex(path, host.ALLOWED.pattern)
            self.assertIsNotNone(host.ALLOWED.fullmatch(path))
        for path in (".env", "data/bot.db", "handlers/../main.py", "scripts/deploy.py",
                     "db/secret.pem", "content/.env", "/etc/hosts"):
            self.assertIsNone(host.ALLOWED.fullmatch(path))

    def test_database_comparison_allows_new_events_but_rejects_loss(self):
        old = self.backup / "old.db"
        new = self.backup / "new.db"
        with sqlite3.connect(old) as a, sqlite3.connect(new) as b:
            a.executescript("""
                create table users(user_id,purchased_guide);
                create table payments(id,user_id,label,amount,product,status,operation_id);
                create table settings(key,value);
                create table events(id,user_id,event_type,created_at,data);
                insert into users values (11,1);
                insert into payments values (1,11,'x',1990,'ultimate_guide','completed','op');
                insert into settings values ('yuan_rate','12');
                insert into events values (1,11,'start','2026-01-01',NULL);
            """)
            a.backup(b)
            b.execute("insert into events values (2,11,'start','2026-01-02',NULL)")
            b.commit()
            host.preserved(old, new)
            b.execute("delete from payments")
            b.commit()
            with self.assertRaises(RuntimeError):
                host.preserved(old, new)
