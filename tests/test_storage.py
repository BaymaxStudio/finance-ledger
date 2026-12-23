"""在独立临时目录中检查账本创建、备份和事务边界。"""

import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from ledger.storage import backup, connect, currency, initialize


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.book = self.root / "source.sqlite3"
        initialize(self.book, "EUR")

    @unittest.skipIf(os.name == "nt", "Windows 文件名不支持冒号")
    def test_relative_names_are_literal_for_creation_and_backup(self) -> None:
        # 相对路径才能触发 SQLite 对 file: 和 :memory: 的特殊处理。
        self.addCleanup(os.chdir, Path.cwd())
        for operation in ("init", "backup"):
            for filename in ("file:existing.db", ":memory:"):
                with self.subTest(operation=operation, filename=filename):
                    os.chdir(tempfile.mkdtemp(dir=self.root))
                    existing = Path("existing.db")
                    initialize(existing, "GBP")
                    before = existing.read_bytes()
                    path = Path(filename)
                    if operation == "init":
                        initialize(path, "EUR")
                    else:
                        with connect(self.book) as db:
                            backup(db, path)
                    self.assertEqual(existing.read_bytes(), before)
                    with connect(path) as copy:
                        self.assertEqual(currency(copy), "EUR")

    def test_existing_files_are_never_overwritten(self) -> None:
        target = self.root / "existing.db"
        target.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            initialize(target, "USD")
        with connect(self.book) as db, self.assertRaises(FileExistsError):
            backup(db, target)
        self.assertEqual(target.read_bytes(), b"keep")

    def test_unrelated_database_rejected_before_write(self) -> None:
        other = self.root / "other.sqlite3"
        with closing(sqlite3.connect(other)) as unrelated:
            unrelated.execute("CREATE TABLE notes(body TEXT)")
        before = other.read_bytes()
        with self.assertRaises(ValueError), connect(other, write=True):
            self.fail("不应打开其他应用的数据库")
        self.assertEqual(other.read_bytes(), before)

    def test_backup_is_an_independent_readable_snapshot(self) -> None:
        target = self.root / "备份 #1" / "账本 %20.sqlite3"
        with connect(self.book, write=True) as db:
            db.execute("INSERT INTO budgets(month,limit_minor) VALUES('2025-04',1234)")
        with connect(self.book) as db:
            backup(db, target)
        with connect(self.book, write=True) as db:
            db.execute("INSERT INTO budgets(month,limit_minor) VALUES('2025-05',5678)")
        with connect(target) as copy:
            self.assertEqual(currency(copy), "EUR")
            self.assertEqual([tuple(r) for r in copy.execute("SELECT month,limit_minor FROM budgets")],
                             [("2025-04", 1234)])

    def test_failed_and_dry_run_transactions_leave_no_changes(self) -> None:
        insert = "INSERT INTO budgets(month,limit_minor) VALUES('2025-04',?)"
        with self.assertRaises(sqlite3.IntegrityError), connect(self.book, write=True) as db:
            db.execute(insert, (1234,))
            db.execute(insert, (-1,))
        with connect(self.book, write=True, dry_run=True) as db:
            db.execute(insert, (5678,))
            self.assertEqual(db.execute("SELECT count(*) FROM budgets").fetchone()[0], 1)
        with connect(self.book) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM budgets").fetchone()[0], 0)
            with self.assertRaises(sqlite3.OperationalError):
                db.execute(insert, (9876,))


if __name__ == "__main__":
    unittest.main()
