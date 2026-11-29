"""极简启动迁移：没有 Alembic，create_all 只建新表，这里负责给已有表补新列。

只做「加列」这一种幂等操作（SQLite 支持 ALTER TABLE ADD COLUMN），
复杂结构变更需要手动处理数据库文件。
"""
from __future__ import annotations

import logging

from sqlalchemy import inspect, text

from .db import engine

logger = logging.getLogger(__name__)

# 表名 -> 需要补的列（列名 -> 列定义 SQL 片段）
_COLUMNS: dict[str, dict[str, str]] = {
    "places": {"user_id": "INTEGER"},
    "ride_orders": {"user_id": "INTEGER"},
    "analyses": {"user_id": "INTEGER"},
    "insert_contours": {"user_id": "INTEGER"},
}


def run_migrations(target=engine) -> None:
    inspector = inspect(target)
    existing_tables = set(inspector.get_table_names())
    with target.begin() as conn:
        for table, cols in _COLUMNS.items():
            if table not in existing_tables:
                continue  # 新库由 create_all 直接建出完整结构
            present = {c["name"] for c in inspector.get_columns(table)}
            for col, ddl in cols.items():
                if col not in present:
                    logger.info("迁移：%s 补列 %s", table, col)
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))
                    conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{table}_{col} ON {table} ({col})"))
