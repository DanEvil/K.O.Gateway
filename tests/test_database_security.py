import aiosqlite
import pytest
import sqlite3
from pathlib import Path
from cryptography.fernet import Fernet
from alembic import command
from alembic.config import Config
from sqlalchemy import URL

import db
import app.db.database as database
from app.core.security import DataEncryptor
from app.db.models import EncryptedString
from config import DB_ENCRYPTION_KEY


def _migration_config(database_path: Path) -> Config:
    migration_config = Config(str(Path(__file__).parent.parent / "alembic.ini"))
    migration_config.set_main_option(
        "script_location",
        str(Path(__file__).parent.parent / "app" / "db" / "migrations"),
    )
    migration_config.attributes["database_url"] = URL.create(
        "sqlite+aiosqlite", database=str(database_path)
    ).render_as_string(hide_password=False)
    return migration_config


def test_data_encryptor_round_trip_and_legacy_plaintext_fallback():
    encryptor = DataEncryptor(DB_ENCRYPTION_KEY)
    encrypted = encryptor.encrypt("panel-secret")

    assert encrypted != "panel-secret"
    assert encryptor.decrypt(encrypted) == "panel-secret"
    assert encryptor.decrypt("legacy-plaintext") == "legacy-plaintext"
    assert encryptor.encrypt(encrypted) == encrypted


def test_encrypted_sqlalchemy_type_uses_fernet():
    encrypted_type = EncryptedString()
    encrypted = encrypted_type.process_bind_param("panel-secret", None)

    assert encrypted != "panel-secret"
    assert encrypted_type.process_result_value(encrypted, None) == "panel-secret"


def test_database_urls_support_async_sqlite_and_postgresql(monkeypatch):
    monkeypatch.setattr(database, "DATABASE_URL", "")
    monkeypatch.setattr(database, "DB_PATH", "customers.db")
    assert database._database_url() == "sqlite+aiosqlite:///customers.db"

    monkeypatch.setattr(database, "DATABASE_URL", "postgresql://user:pass@db/wdtt")
    assert database._database_url() == "postgresql+asyncpg://user:pass@db/wdtt"


@pytest.mark.asyncio
async def test_server_passwords_are_encrypted_in_storage_and_read_as_plaintext(tmp_path, monkeypatch):
    database_path = tmp_path / "encrypted-servers.db"
    monkeypatch.setattr(db, "DB_PATH", str(database_path))
    await db.init_db()

    server_id = await db.add_server(
        "panel",
        "https://panel.example",
        "admin",
        "panel-secret",
        ssh_host="panel.example",
        ssh_user="root",
        ssh_password="ssh-secret",
    )

    async with db.conn() as connection:
        stored = await (await connection.execute(
            "SELECT password, ssh_password FROM servers WHERE id = ?", (server_id,)
        )).fetchone()
        journal = await (await connection.execute("PRAGMA journal_mode")).fetchone()

    server = await db.get_server(server_id)
    assert stored["password"] != "panel-secret"
    assert stored["ssh_password"] != "ssh-secret"
    assert server["password"] == "panel-secret"
    assert server["ssh_password"] == "ssh-secret"
    assert journal["journal_mode"].lower() == "wal"


@pytest.mark.asyncio
async def test_legacy_server_password_is_read_and_encryption_migration_is_idempotent(tmp_path, monkeypatch):
    database_path = tmp_path / "legacy-servers.db"
    monkeypatch.setattr(db, "DB_PATH", str(database_path))
    await db.init_db()
    async with aiosqlite.connect(database_path) as connection:
        await connection.execute(
            "INSERT INTO servers (name, base_url, username, password, verify_ssl, created_at, ssh_password) "
            "VALUES (?, ?, ?, ?, 0, 1, ?)",
            ("legacy", "https://panel.example", "admin", "old-panel-secret", "old-ssh-secret"),
        )
        await connection.commit()

    assert (await db.get_server(1))["password"] == "old-panel-secret"
    from scripts.encrypt_server_passwords import encrypt_server_passwords

    await encrypt_server_passwords()
    await encrypt_server_passwords()
    server = await db.get_server(1)
    assert server["password"] == "old-panel-secret"
    assert server["ssh_password"] == "old-ssh-secret"
    async with db.conn() as connection:
        stored = await (await connection.execute(
            "SELECT password, ssh_password FROM servers WHERE id = 1"
        )).fetchone()
    assert Fernet(DB_ENCRYPTION_KEY.encode()).decrypt(stored["password"].encode()).decode() == "old-panel-secret"
    assert Fernet(DB_ENCRYPTION_KEY.encode()).decrypt(stored["ssh_password"].encode()).decode() == "old-ssh-secret"


def test_alembic_migration_adds_profiles_without_changing_expiry_or_payments(tmp_path):
    database_path = tmp_path / "existing-copy.db"
    with sqlite3.connect(database_path) as connection:
        connection.executescript(
            """
            CREATE TABLE customers (
                telegram_id INTEGER PRIMARY KEY,
                expires_at INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE payments (
                id INTEGER PRIMARY KEY,
                telegram_id INTEGER NOT NULL,
                payment_id TEXT NOT NULL,
                amount TEXT NOT NULL,
                status TEXT NOT NULL
            );
            INSERT INTO customers VALUES (123, 2000000000, 100);
            INSERT INTO payments VALUES (1, 123, 'payment-1', '249.00', 'paid');
            """
        )

    command.upgrade(_migration_config(database_path), "head")

    with sqlite3.connect(database_path) as connection:
        customer = connection.execute(
            "SELECT expires_at, sub_token, vless_profile, openflux_profile FROM customers "
            "WHERE telegram_id = 123"
        ).fetchone()
        payment = connection.execute(
            "SELECT payment_id, amount, status FROM payments WHERE id = 1"
        ).fetchone()
        customer_count = connection.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
        journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]

    assert customer[0] == 2_000_000_000
    assert len(customer[1]) >= 40
    assert customer[2:] == (None, None)
    assert payment == ("payment-1", "249.00", "paid")
    assert customer_count == 1
    assert journal_mode.lower() == "wal"


def test_alembic_migration_bootstraps_a_complete_customer_table(tmp_path):
    database_path = tmp_path / "new-database.db"
    command.upgrade(_migration_config(database_path), "head")

    with sqlite3.connect(database_path) as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(customers)")
        }

    assert {
        "telegram_id",
        "wdtt_password",
        "expires_at",
        "sub_token",
        "vless_profile",
        "openflux_profile",
        "auto_renew",
        "payment_method_id",
        "created_at",
    }.issubset(columns)
