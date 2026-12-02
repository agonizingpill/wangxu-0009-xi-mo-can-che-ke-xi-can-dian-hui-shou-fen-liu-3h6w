"""One test schema shared by direct domain calls and HTTP requests, cleared per test."""
import os

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql://wangxu@127.0.0.1:17999/wangxu")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("PROJECT_ID", "wangxu-0009")
os.environ.setdefault("JWT_SECRET", "0123456789abcdef0123456789abcdef")

from psycopg import connect  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

from core.bootstrap import migrate  # noqa: E402
from core.db import transaction  # noqa: E402
from core.passwords import encode_password  # noqa: E402

ADMIN = {"id": 1, "username": "admin", "role": "admin"}
OPERATOR = {"id": 2, "username": "operator", "role": "operator"}
VIEWER = {"id": 3, "username": "viewer", "role": "viewer"}

SCHEMA = "pytest_wangxu"
TABLES = (
    "bin_dispatches", "bin_allocations", "wash_bins", "fold_screenings",
    "fold_line_decisions", "fold_line_inspections", "fold_line_trial_mats",
    "fold_line_trials", "active_fold_lines", "returned_mats", "mat_handovers",
    "clean_fold_references", "jobs", "audit_events", "users",
)


def _ensure_schema():
    admin = connect(os.environ["DATABASE_URL"], autocommit=True)
    admin.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
    admin.execute(f'ALTER ROLE wangxu SET search_path TO {SCHEMA}, public')
    admin.close()
    with transaction():
        migrate()


_ensure_schema()


@pytest.fixture()
def conn():
    db = connect(os.environ["DATABASE_URL"], row_factory=dict_row, autocommit=True)
    db.execute("TRUNCATE " + ", ".join(TABLES) + " RESTART IDENTITY CASCADE")
    for username, role in (("admin", "admin"), ("operator", "operator"), ("viewer", "viewer")):
        db.execute(
            "INSERT INTO users(username,password,role) VALUES (%s,%s,%s)",
            (username, encode_password("x"), role),
        )
    yield db
    db.close()
