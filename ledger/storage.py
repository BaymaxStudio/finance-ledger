"""只打开本工具创建的账本。写命令以一次事务为单位。"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterator

APP_ID = 1179403313
SCHEMA = 2
DEFAULT_PATH = Path("private") / "ledger.sqlite3"


@contextmanager
def create_file(path: Path) -> Iterator[None]:
    """只创建新文件。失败时仅清除本次创建的半成品。"""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    completed = False
    try:
        yield
        completed = True
    finally:
        if not completed:
            path.unlink(missing_ok=True)


def _open_file(path: Path, *, write: bool) -> sqlite3.Connection:
    # 统一编码绝对路径，避免 SQLite 把文件名 file:… 或 :memory: 当成特殊目标。
    # 新文件已由 create_file 独占创建，此处无需允许 SQLite 另建文件。
    uri = path.resolve().as_uri() + ("?mode=rw" if write else "?mode=ro")
    return sqlite3.connect(uri, uri=True, isolation_level=None)


def _sql(name: str) -> str:
    return Path(__file__).with_name(name).read_text(encoding="utf-8") + "\n"


def _extensions() -> str:
    return _sql("planning.sql") + _sql("maintenance.sql") + _sql("sharing.sql")


def initialize(path: Path, currency: str) -> None:
    if not re.fullmatch("[A-Za-z]{3}", currency):
        raise ValueError("请明确给出三位币种代码")
    schema = _sql("schema.sql") + _extensions()
    with create_file(path), closing(_open_file(path, write=True)) as db, db:
        db.executescript("BEGIN IMMEDIATE;\n" + schema)
        db.execute("INSERT INTO book VALUES(1,?)", (currency.upper(),))


def currency(db: sqlite3.Connection) -> str:
    return db.execute("SELECT currency FROM book WHERE id=1").fetchone()[0]


@contextmanager
def connect(path: Path, *, write: bool = False, dry_run: bool = False) -> Iterator[sqlite3.Connection]:
    if not path.is_file():
        raise ValueError(f"账本不存在 {path}，请先用 init 新建")
    with closing(_open_file(path, write=write)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA trusted_schema = OFF")
        if db.execute("PRAGMA application_id").fetchone()[0] != APP_ID:
            raise ValueError("文件不是此版本创建的通用账本，请另建空库。原文件未迁移")
        if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA:
            raise ValueError("通用版账本版本不匹配。旧版 0.1 可用 upgrade 新文件名 升级副本")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield db
            if write and not dry_run:
                db.commit()
        finally:
            if db.in_transaction:
                db.rollback()


def backup(db: sqlite3.Connection, path: Path) -> None:
    with create_file(path), closing(_open_file(path, write=True)) as copy:
        db.backup(copy)
        if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("备份文件校验失败")


def upgrade(source: Path, target: Path) -> None:
    """只允许升级早期通用版，操作对象始终为新副本。"""
    with closing(_open_file(source, write=False)) as db, create_file(target):
        db.execute("BEGIN")
        if (db.execute("PRAGMA application_id").fetchone()[0] != APP_ID or
                db.execute("PRAGMA user_version").fetchone()[0] != 1):
            raise ValueError("仅支持将通用版 0.1 的账本升级到新文件")
        with closing(_open_file(target, write=True)) as copy, copy:
            db.backup(copy)
            copy.execute("PRAGMA trusted_schema=OFF")
            copy.executescript("BEGIN IMMEDIATE;\n" + _sql("upgrade.sql") + _extensions())
            if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or copy.execute(
                    "PRAGMA foreign_key_check").fetchone():
                raise ValueError("升级副本未通过数据库检查")


def _tables(db: sqlite3.Connection) -> dict[str, list[str]]:
    tables = db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid")
    return {name: [c[1] for c in db.execute("SELECT * FROM pragma_table_info(?)", (name,))] for name, in tables}


def export(db: sqlite3.Connection, path: Path) -> None:
    """只保存关系表和版本。恢复时视图和约束始终来自本地程序。"""
    with closing(sqlite3.connect(":memory:")) as schema:
        schema.executescript(_sql("schema.sql") + _extensions())
        existing = _tables(schema)
    tables = {name: [dict(row) for row in db.execute(f'SELECT * FROM "{name}"')] for name in existing}
    with create_file(path):
        path.write_text(json.dumps({"format": "finance-ledger", "schema": SCHEMA, "tables": tables},
                                   ensure_ascii=False, indent=2), encoding="utf-8")


def recover(source: Path, target: Path) -> None:
    """只在一个新文件内恢复数据，用本地建表语句和绑定参数处理快照。"""
    from .core import validate

    snapshot = json.loads(source.read_text(encoding="utf-8-sig"))
    if (not isinstance(snapshot, dict) or snapshot.get("format") != "finance-ledger"
            or snapshot.get("schema") != SCHEMA or not isinstance(snapshot.get("tables"), dict)):
        raise ValueError("无法识别的账本快照或版本")
    data = snapshot["tables"]
    with create_file(target), closing(_open_file(target, write=True)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript("BEGIN IMMEDIATE;\n" + _sql("schema.sql") + _extensions())
        db.execute("PRAGMA defer_foreign_keys=ON")
        schema = _tables(db)
        if set(data) != set(schema) or not isinstance(data["book"], list) or len(data["book"]) != 1:
            raise ValueError("快照表结构不一致或缺少账本")
        for name, fields in schema.items():
            rows = data[name]
            if not isinstance(rows, list) or any(not isinstance(row, dict) or row.keys() != set(fields) for row in rows):
                raise ValueError(f"快照表 {name} 字段不完整")
            marks = ",".join("?" for _ in fields)
            db.executemany(f'INSERT INTO "{name}" VALUES({marks})', ([r[k] for k in fields] for r in rows))
        validate(db)
