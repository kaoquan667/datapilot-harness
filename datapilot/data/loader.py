"""把 data/ 下的 CSV 装进内存 SQLite，作为工具的「数据库」。

为什么用 SQLite 而不是 pandas：
1. Python 标准库自带，零安装依赖，答辩机器上不会因为装包失败而卡住；
2. SQL 是模型最熟悉的查询语言，比让它写 pandas 代码更少出错；
3. 只读连接 + 单语句限制，天然形成一个小沙箱。
"""

from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

TYPE_RULES = (
    ("int", {"quantity", "qty", "count", "num", "id_no"}),
    ("real", {
        "unit_price", "amount", "gross", "net", "cost", "price", "rate",
        "discount", "score", "salary", "fee", "tax", "total",
    }),
    ("text", set()),
)


def _guess_type(column: str, samples: list[str]) -> str:
    lowered = column.lower()
    for sql_type, hints in TYPE_RULES:
        if hints and any(h in lowered for h in hints):
            return sql_type
    # 后端兜底：看样本能不能整体转成数字
    ok_int = ok_real = True
    for s in samples:
        s = s.strip()
        if not s:
            continue
        try:
            int(s)
        except ValueError:
            ok_int = False
        try:
            float(s)
        except ValueError:
            ok_real = False
    if ok_int:
        return "int"
    if ok_real:
        return "real"
    return "text"


class Database:
    """内存 SQLite 封装。只暴露只读查询能力。"""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.tables: dict[str, int] = {}
        self._load()

    # ---------- 装载 ----------
    def _load(self) -> None:
        files = sorted(self.data_dir.glob("*.csv"))
        if not files:
            raise FileNotFoundError(f"{self.data_dir} 下没有 CSV 文件")
        for f in files:
            table = f.stem.lower()
            with open(f, encoding="utf-8-sig", newline="") as fh:
                reader = csv.DictReader(fh)
                columns = reader.fieldnames or []
                rows = list(reader)
            if not columns:
                continue
            types = {
                c: _guess_type(c, [r.get(c, "") for r in rows[:50]]) for c in columns
            }
            ddl = ", ".join(f'"{c}" {types[c]}' for c in columns)
            self.conn.execute(f'CREATE TABLE "{table}" ({ddl})')
            placeholders = ", ".join("?" for _ in columns)
            cols = ", ".join(f'"{c}"' for c in columns)
            payload = [
                tuple(_coerce(r.get(c), types[c]) for c in columns) for r in rows
            ]
            self.conn.executemany(
                f'INSERT INTO "{table}" ({cols}) VALUES ({placeholders})', payload
            )
            self.conn.commit()
            self.tables[table] = len(rows)

    # ---------- 元信息 ----------
    def table_names(self) -> list[str]:
        return list(self.tables)

    def describe(self, table: str) -> dict:
        if table not in self.tables:
            raise KeyError(f"未知表 {table}，可用表：{', '.join(self.tables)}")
        cols = self.conn.execute(f'PRAGMA table_info("{table}")').fetchall()
        sample = self.conn.execute(f'SELECT * FROM "{table}" LIMIT 3').fetchall()
        return {
            "table": table,
            "row_count": self.tables[table],
            "columns": [{"name": c["name"], "type": c["type"]} for c in cols],
            "sample_rows": [dict(r) for r in sample],
        }

    # ---------- 查询 ----------
    def query(self, sql: str, limit: int = 200) -> dict:
        statement = sql.strip().rstrip(";")
        head = statement.lstrip("(").split(None, 1)[0].lower() if statement else ""
        if head not in ("select", "with"):
            raise ValueError("只允许 SELECT / WITH 查询，写操作会被拒绝")
        if ";" in statement:
            raise ValueError("一次只能执行一条语句")
        cur = self.conn.execute(statement)
        rows = cur.fetchmany(limit + 1)
        truncated = len(rows) > limit
        rows = rows[:limit]
        return {
            "columns": [d[0] for d in cur.description] if cur.description else [],
            "rows": [list(r) for r in rows],
            "row_count": len(rows),
            "truncated": truncated,
        }


def _coerce(value: str | None, sql_type: str):
    if value is None or value == "":
        return None
    if sql_type == "int":
        try:
            return int(float(value))
        except ValueError:
            return None
    if sql_type == "real":
        try:
            return float(value)
        except ValueError:
            return None
    return value
