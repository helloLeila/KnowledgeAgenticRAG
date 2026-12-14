"""数据库初始化必须保留已有业务数据。"""

from __future__ import annotations

import sqlite3

from app.core import database
from app.core.config import Settings


def test_ensure_business_database_preserves_existing_rows(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "business.sqlite"
    settings = Settings(_env_file=None, business_db_path=db_path)
    monkeypatch.setattr(database, "get_settings", lambda: settings)

    database.ensure_business_database()
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO employees (
                user_id, username, name, role, department, manager_id, phone,
                id_card, annual_leave, contract_end
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("preserved-user", "preserved", "Preserved User", "employee", "IT", None, "", "", 5, "2030-01-01"),
        )
        connection.commit()

    database.ensure_business_database()

    with sqlite3.connect(db_path) as connection:
        row = connection.execute(
            "SELECT name FROM employees WHERE user_id = ?",
            ("preserved-user",),
        ).fetchone()

    assert row == ("Preserved User",)


def test_seed_business_database_is_explicit_idempotent_and_non_destructive(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "business.sqlite"
    settings = Settings(_env_file=None, business_db_path=db_path)
    monkeypatch.setattr(database, "get_settings", lambda: settings)

    database.ensure_business_database()
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO employees (
                user_id, username, name, role, department, manager_id, phone,
                id_card, annual_leave, contract_end
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("preserved-user", "preserved", "Custom Name", "employee", "IT", None, "", "", 5, "2030-01-01"),
        )
        connection.commit()

    database.seed_business_database()
    database.seed_business_database()

    with sqlite3.connect(db_path) as connection:
        custom = connection.execute(
            "SELECT name FROM employees WHERE user_id = ?",
            ("preserved-user",),
        ).fetchone()
        seeded_count = connection.execute(
            "SELECT COUNT(*) FROM employees WHERE user_id = ?",
            ("u-1001",),
        ).fetchone()[0]

    assert custom == ("Custom Name",)
    assert seeded_count == 1
