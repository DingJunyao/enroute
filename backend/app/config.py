"""运行环境配置（数据库路径、监听地址等），服务商 key 存在数据库 config_kv 中。"""
import os
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent

DB_URL = os.environ.get("ENROUTE_DB", f"sqlite:///{BACKEND_DIR / 'data' / 'enroute.db'}")
HOST = os.environ.get("ENROUTE_HOST", "127.0.0.1")
PORT = int(os.environ.get("ENROUTE_PORT", "8000"))
