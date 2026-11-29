"""SQLAlchemy 引擎与会话管理。"""
from datetime import datetime, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from . import config

engine = create_engine(
    config.DB_URL,
    connect_args={"check_same_thread": False} if config.DB_URL.startswith("sqlite") else {},
)


class Base(DeclarativeBase):
    pass


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def init_db() -> None:
    from . import models  # noqa: F401 确保模型注册
    from .migrations import run_migrations

    if config.DB_URL.startswith("sqlite:///"):
        import pathlib

        raw = config.DB_URL.removeprefix("sqlite:///")
        if raw and raw != ":memory:":
            pathlib.Path(raw).parent.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(engine)
    run_migrations()


def with_session() -> Session:
    """命令行/服务层直接使用的短会话。"""
    return SessionLocal()
