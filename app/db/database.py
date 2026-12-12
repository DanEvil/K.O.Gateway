"""Async SQLAlchemy database connections with the legacy SQL repository API."""
import re
import sqlite3
import secrets
import time
import uuid as uuid_module
from collections.abc import Mapping
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from sqlalchemy import URL, event, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from config import DATABASE_URL, DB_ENCRYPTION_KEY, DB_PATH, VK_TOKEN_MAX_USERS
from app.core.security import DataEncryptor


def _database_url() -> str:
    if DATABASE_URL:
        if DATABASE_URL.startswith("postgres://"):
            return DATABASE_URL.replace("postgres://", "postgresql+asyncpg://", 1)
        if DATABASE_URL.startswith("postgresql://"):
            return DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)
        if DATABASE_URL.startswith("sqlite://"):
            return DATABASE_URL.replace("sqlite://", "sqlite+aiosqlite://", 1)
        return DATABASE_URL
    return str(URL.create("sqlite+aiosqlite", database=DB_PATH))


def _configure_sqlite_connection(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.close()


def _create_engine(url: str) -> AsyncEngine:
    options = {"pool_pre_ping": True}
    if url.startswith("sqlite+"):
        options["poolclass"] = NullPool
    database_engine = create_async_engine(url, **options)
    if database_engine.url.get_backend_name() == "sqlite":
        event.listen(database_engine.sync_engine, "connect", _configure_sqlite_connection)
    return database_engine


engine = _create_engine(_database_url())
_engine_url = _database_url()


async def _get_engine() -> AsyncEngine:
    global engine, _engine_url
    url = _database_url()
    if url != _engine_url:
        previous_engine = engine
        engine = _create_engine(url)
        _engine_url = url
        await previous_engine.dispose()
    return engine


class _Result:
    def __init__(self, result, lastrowid: int | None = None):
        self._result = result
        self.lastrowid = lastrowid if lastrowid is not None else getattr(result, "lastrowid", None)
        self.rowcount = result.rowcount

    async def fetchone(self):
        row = self._result.fetchone()
        return _Row(row) if row is not None else None

    async def fetchall(self):
        return [_Row(row) for row in self._result.fetchall()]


class _Row(Mapping):
    def __init__(self, row):
        self._mapping = row._mapping
        self._values = tuple(row)

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return self._mapping[key]

    def __iter__(self):
        return iter(self._mapping)

    def __len__(self):
        return len(self._mapping)


class _Connection:
    """Keep the existing parameterized SQL repository API on SQLAlchemy async connections."""

    def __init__(self, connection: AsyncConnection):
        self._connection = connection
        self._is_sqlite = connection.dialect.name == "sqlite"

    async def commit(self) -> None:
        await self._connection.commit()

    async def execute(self, statement: str, parameters=()) -> _Result:
        statement = statement.strip()
        if statement.upper().startswith("PRAGMA "):
            if self._is_sqlite:
                if statement.lower().startswith("pragma table_info("):
                    return _Result(await self._connection.execute(text(statement)))
                if statement.lower() == "pragma journal_mode":
                    return _Result(await self._connection.exec_driver_sql(statement))
                return _Result(await self._connection.exec_driver_sql("SELECT 1"))
            table = re.fullmatch(r"PRAGMA\s+table_info\((\w+)\)", statement, re.IGNORECASE)
            if table:
                result = await self._connection.execute(
                    text(
                        "SELECT column_name AS name FROM information_schema.columns "
                        "WHERE table_schema = current_schema() AND table_name = :table_name "
                        "ORDER BY ordinal_position"
                    ),
                    {"table_name": table.group(1)},
                )
                return _Result(result)
            return _Result(await self._connection.execute(text("SELECT 1")))

        if not self._is_sqlite:
            statement = statement.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
            statement = _postgres_insert_compat(statement)
            statement, parameters = _postgres_parameters(statement, parameters)
            result = await self._connection.execute(text(statement), parameters)
        else:
            result = await self._connection.exec_driver_sql(statement, parameters)
        return _Result(result)

    async def executescript(self, script: str) -> None:
        pending = ""
        for line in script.splitlines():
            pending += line + "\n"
            if sqlite3.complete_statement(pending):
                if pending.strip():
                    await self.execute(pending)
                pending = ""
        if pending.strip():
            await self.execute(pending)


def _postgres_insert_compat(statement: str) -> str:
    replace_match = re.match(
        r"INSERT\s+OR\s+REPLACE\s+INTO\s+(site_sessions|login_requests)\s*\((.*?)\)\s*VALUES",
        statement,
        re.IGNORECASE | re.DOTALL,
    )
    if replace_match:
        table = replace_match.group(1).lower()
        columns = [column.strip() for column in replace_match.group(2).split(",")]
        conflict_column = "session_id" if table == "site_sessions" else "code"
        updates = ", ".join(
            f"{column}=excluded.{column}" for column in columns if column != conflict_column
        )
        statement = re.sub(r"INSERT\s+OR\s+REPLACE", "INSERT", statement, count=1, flags=re.IGNORECASE)
        return f"{statement} ON CONFLICT ({conflict_column}) DO UPDATE SET {updates}"
    if re.match(r"INSERT\s+OR\s+IGNORE\s+INTO\b", statement, re.IGNORECASE):
        statement = re.sub(r"INSERT\s+OR\s+IGNORE", "INSERT", statement, count=1, flags=re.IGNORECASE)
        return statement.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
    return statement


def _postgres_parameters(statement: str, parameters):
    if not parameters:
        return statement, {}
    values = tuple(parameters)
    names = iter(range(len(values)))
    bind_values = {}

    def replace(_match):
        index = next(names)
        key = f"p{index}"
        bind_values[key] = values[index]
        return f":{key}"

    return re.sub(r"\?", replace, statement), bind_values


@asynccontextmanager
async def conn():
    database_engine = await _get_engine()
    async with database_engine.connect() as connection:
        try:
            yield _Connection(connection)
        except Exception:
            await connection.rollback()
            raise
        else:
            if connection.in_transaction():
                await connection.commit()


async def init_db() -> None:
    async with conn() as db:
        # WAL: чтение не блокирует запись (важно при фоновых воркерах).
        # Режим хранится в файле БД, поэтому достаточно выставить один раз.
        await db.execute("PRAGMA journal_mode=WAL")
        await db.executescript(
            """
            CREATE TABLE IF NOT EXISTS customers (
                telegram_id  INTEGER PRIMARY KEY,
                username     TEXT,
                wdtt_password TEXT,
                expires_at   INTEGER NOT NULL DEFAULT 0,
                plan_id      TEXT,
                server_id    INTEGER,
                sub_id       TEXT,
                sub_token    TEXT,
                vless_profile TEXT,
                openflux_profile TEXT,
                auto_renew   INTEGER NOT NULL DEFAULT 0,   -- 1 = автоматически продлевать на 1 месяц
                notify_hours INTEGER NOT NULL DEFAULT 0,   -- за сколько часов уведомлять о списании (0 = не уведомлять)
                payment_method_id TEXT,                     -- сохранённый способ оплаты ЮKassa (карта)
                renew_notified INTEGER NOT NULL DEFAULT 0,  -- уведомление о скором списании уже отправлено
                renew_charge_exp INTEGER NOT NULL DEFAULT 0, -- expires_at, за который уже пытались списать
                renew_charge_at INTEGER NOT NULL DEFAULT 0,  -- время последней попытки списания
                renew_charge_payment_id TEXT,               -- платёж автопродления (если списание создано)
                created_at   INTEGER NOT NULL
                        );

            CREATE TABLE IF NOT EXISTS payments (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                username    TEXT,
                payment_id  TEXT NOT NULL UNIQUE,
                plan_id     TEXT NOT NULL,
                amount      TEXT NOT NULL,
                status      TEXT NOT NULL DEFAULT 'pending',
                created_at  INTEGER NOT NULL,
                paid_at     INTEGER
            );

            -- F05/F07: персистентный журнал выдачи — один платёж = одна выдача
            -- с фиксированной целевой датой (target_expires), переживает рестарт
            CREATE TABLE IF NOT EXISTS fulfillments (
                payment_id     TEXT PRIMARY KEY,
                telegram_id    INTEGER NOT NULL,
                plan_id        TEXT NOT NULL,
                target_expires INTEGER NOT NULL,   -- к какому сроку применяем платёж
                status         TEXT NOT NULL DEFAULT 'processing',  -- processing | applied | failed
                created_at     INTEGER NOT NULL,
                applied_at     INTEGER
            );

            CREATE TABLE IF NOT EXISTS trials (
                telegram_id INTEGER PRIMARY KEY,
                used_at     INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS referrals (
                referred_id  INTEGER PRIMARY KEY,
                referrer_id  INTEGER NOT NULL,
                created_at   INTEGER NOT NULL,
                rewarded     INTEGER NOT NULL DEFAULT 0,
                rewarded_at  INTEGER
            );

            CREATE TABLE IF NOT EXISTS identities (
                provider   TEXT NOT NULL,          -- 'telegram' | 'email' | 'site'
                subject    TEXT NOT NULL,          -- telegram_id / email / site_user_id
                user_id    INTEGER NOT NULL,       -- канонический id (customers.telegram_id)
                created_at INTEGER NOT NULL,
                PRIMARY KEY (provider, subject)    -- F01: одна идентичность — один аккаунт
            );

            CREATE TABLE IF NOT EXISTS servers (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                name        TEXT NOT NULL,
                base_url    TEXT NOT NULL,
                username    TEXT NOT NULL,
                password    TEXT NOT NULL,
                verify_ssl  INTEGER NOT NULL DEFAULT 0,
                created_at  INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS plans (
                id          TEXT PRIMARY KEY,
                name        TEXT NOT NULL,
                days        INTEGER NOT NULL,
                price       REAL NOT NULL,
                traffic_gb  INTEGER NOT NULL DEFAULT 0,
                max_devices INTEGER NOT NULL DEFAULT 1,
                sort_order  INTEGER NOT NULL DEFAULT 0,
                created_at  INTEGER NOT NULL
            );

            -- Отдельные ссылки для членов семьи в рамках max_devices владельца.
            CREATE TABLE IF NOT EXISTS sub_tokens (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id    INTEGER NOT NULL,
                token      TEXT NOT NULL UNIQUE,
                label      TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_sub_tokens_user ON sub_tokens(user_id);
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS push_subscriptions (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id    INTEGER NOT NULL,
                endpoint   TEXT NOT NULL UNIQUE,
                p256dh     TEXT NOT NULL,
                auth       TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )
            """
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_push_user ON push_subscriptions(user_id)"
        )

        # Миграция: добавляем server_id в существующую таблицу customers
        cols = [r["name"] for r in (await (await db.execute("PRAGMA table_info(customers)")).fetchall())]
        if "server_id" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN server_id INTEGER")
        # Миграция: добавляем sub_id в существующую таблицу customers
        if "sub_id" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN sub_id TEXT")
        if "sub_token" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN sub_token TEXT")
        if "vless_profile" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN vless_profile TEXT")
        if "openflux_profile" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN openflux_profile TEXT")
        missing_tokens = await (await db.execute(
            "SELECT telegram_id FROM customers WHERE sub_token IS NULL OR sub_token = ''"
        )).fetchall()
        for customer in missing_tokens:
            await db.execute(
                "UPDATE customers SET sub_token = ? WHERE telegram_id = ? AND (sub_token IS NULL OR sub_token = '')",
                (secrets.token_urlsafe(24), customer["telegram_id"]),
            )
        # Миграция: битовая маска отправленных напоминаний (за 3/2/1 день)
        if "reminder_sent" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN reminder_sent INTEGER NOT NULL DEFAULT 0")
        # Миграция: было ли отправлено предупреждение о трафике (<150 МБ)
        if "traffic_notified" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN traffic_notified INTEGER NOT NULL DEFAULT 0")
        # Миграция: реальный telegram_id для уведомлений (для сайт-аккаунтов, привязанных к TG)
        if "notify_tg_id" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN notify_tg_id INTEGER")
        # Миграция: автопродление подписки (на 1 месяц) + уведомление о списании + сохранённый способ оплаты
        if "auto_renew" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN auto_renew INTEGER NOT NULL DEFAULT 0")
        if "notify_hours" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN notify_hours INTEGER NOT NULL DEFAULT 0")
        if "payment_method_id" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN payment_method_id TEXT")
        if "renew_notified" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN renew_notified INTEGER NOT NULL DEFAULT 0")
        # Миграция: защита от повторного списания при автопродлении
        if "renew_charge_exp" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN renew_charge_exp INTEGER NOT NULL DEFAULT 0")
        if "renew_charge_at" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN renew_charge_at INTEGER NOT NULL DEFAULT 0")
        if "renew_charge_payment_id" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN renew_charge_payment_id TEXT")
        # Миграция: email владельца аккаунта (F01: detecting hash-collision merges)
        if "email" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN email TEXT")
        # Миграция: ленивая инициализация VK hash (создаём только при первом подключении по VLESS)
        if "vk_hash_initialized" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN vk_hash_initialized INTEGER NOT NULL DEFAULT 0")
        if "vk_hash_created_at" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN vk_hash_created_at INTEGER NOT NULL DEFAULT 0")
        # Миграция: персональный UUID для VLESS (свой доступ на сервер у каждого клиента)
        if "vless_uuid" not in cols:
            await db.execute("ALTER TABLE customers ADD COLUMN vless_uuid TEXT")

        # Миграция: VIP / пауза / обещанный платёж / UTM / промо (Этап 2)
        customer_columns = {
            "is_vip": "INTEGER NOT NULL DEFAULT 0",
            "is_paused": "INTEGER NOT NULL DEFAULT 0",
            "paused_at": "INTEGER NOT NULL DEFAULT 0",
            "last_promise_at": "INTEGER NOT NULL DEFAULT 0",
            "custom_direct_domains": "TEXT NOT NULL DEFAULT '[]'",
            "low_data_mode": "INTEGER NOT NULL DEFAULT 0",
            "expert_mode": "INTEGER NOT NULL DEFAULT 0",
            "aivpn_uri": "TEXT",
            "utm_source": "TEXT",
            "ref_percent": "INTEGER NOT NULL DEFAULT 0",
            "yookassa_payment_method_id": "TEXT",
            "agreed_to_terms_at": "INTEGER NOT NULL DEFAULT 0",
        }
        for column, ddl in customer_columns.items():
            if column not in cols:
                await db.execute(f"ALTER TABLE customers ADD COLUMN {column} {ddl}")

        # Миграции таблицы servers: SSH-доступ для автоустановки панели
        scols = [r["name"] for r in (await (await db.execute("PRAGMA table_info(servers)")).fetchall())]
        if "ssh_host" not in scols:
            await db.execute("ALTER TABLE servers ADD COLUMN ssh_host TEXT")
        if "ssh_port" not in scols:
            await db.execute("ALTER TABLE servers ADD COLUMN ssh_port INTEGER")
        if "ssh_user" not in scols:
            await db.execute("ALTER TABLE servers ADD COLUMN ssh_user TEXT")
        if "ssh_password" not in scols:
            await db.execute("ALTER TABLE servers ADD COLUMN ssh_password TEXT")

        # Миграция: релей, нагрузка и параметры всех транспортов (Этап 2)
        server_columns = {
            "relay_host": "TEXT NOT NULL DEFAULT '168.80.1.143'",
            "relay_port": "INTEGER NOT NULL DEFAULT 8000",
            "bandwidth_percent": "INTEGER NOT NULL DEFAULT 0",
            "is_vip_only": "INTEGER NOT NULL DEFAULT 0",
            "reality_sni": "TEXT",
            "reality_pbk": "TEXT",
            "reality_sid": "TEXT",
            "xhttp_path": "TEXT",
            "ws_path": "TEXT",
            "cdn_host": "TEXT",
            "hysteria2_port": "INTEGER",
            "hysteria2_obfs": "TEXT",
            "warp_enabled": "INTEGER NOT NULL DEFAULT 0",
            "openflux_config": "TEXT",
            "trusttunnel_port": "INTEGER",
            "s3_bypass_config": "TEXT",
            "amneziawg_config": "TEXT",
            "anytls_port": "INTEGER",
            "dnstt_domain": "TEXT",
            "dnstt_pubkey": "TEXT",
            "cloud_gateway_host": "TEXT",
            "country_code": "TEXT",
            "latitude": "REAL",
            "longitude": "REAL",
            "aivpn_enabled": "INTEGER NOT NULL DEFAULT 0",
            "aivpn_port": "INTEGER NOT NULL DEFAULT 8443",
            "aivpn_relay_port": "INTEGER NOT NULL DEFAULT 8001",
            # Аренда VPS: срок оплаты и месячная стоимость.
            "paid_until": "DATETIME",
            "monthly_cost_rub": "REAL NOT NULL DEFAULT 0",
            "rent_notified_5d": "INTEGER NOT NULL DEFAULT 0",
            "rent_notified_1d": "INTEGER NOT NULL DEFAULT 0",
        }
        for column, ddl in server_columns.items():
            if column not in scols:
                await db.execute(f"ALTER TABLE servers ADD COLUMN {column} {ddl}")
        await db.execute(
            "CREATE INDEX IF NOT EXISTS ix_servers_paid_until ON servers(paid_until)"
        )

        # Промокоды (Этап 2)
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS promocodes (
                code             TEXT PRIMARY KEY,
                discount_percent INTEGER NOT NULL DEFAULT 0,
                bonus_days       INTEGER NOT NULL DEFAULT 0,
                max_uses         INTEGER NOT NULL DEFAULT 0,
                used_count       INTEGER NOT NULL DEFAULT 0,
                expires_at       INTEGER NOT NULL DEFAULT 0,
                created_at       INTEGER NOT NULL DEFAULT 0
            )
            """
        )

        # VK-аккаунты (cookies профилей VK для создания хешей) и учёт выданных хешей
        await db.executescript(
        """
        CREATE TABLE IF NOT EXISTS vk_accounts (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        label       TEXT NOT NULL,
        cookies     TEXT NOT NULL,          -- JSON-массив cookies или строка "k=v; ..."
        active      INTEGER NOT NULL DEFAULT 1,
        created_at  INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS vk_issued (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        server_id     INTEGER NOT NULL,
        vk_account_id INTEGER NOT NULL,
        user_password TEXT NOT NULL,
        vk_hash       TEXT NOT NULL,
        created_at    INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS vk_tokens (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        label          TEXT NOT NULL UNIQUE,
        access_token   TEXT NOT NULL,
        auth_kind      TEXT NOT NULL DEFAULT 'cookies',
        assigned_users INTEGER NOT NULL DEFAULT 0,
        max_users      INTEGER NOT NULL DEFAULT 12,
        error_count    INTEGER NOT NULL DEFAULT 0,
        cooldown_until DATETIME,
        is_active      INTEGER NOT NULL DEFAULT 1,
        created_at     DATETIME NOT NULL,
        last_used_at   DATETIME,
        last_error     TEXT
        );
        """
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_vk_tokens_active ON vk_tokens(is_active, cooldown_until)"
        )
        await db.execute("CREATE INDEX IF NOT EXISTS idx_vk_issued_server ON vk_issued(server_id, vk_account_id)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_vk_issued_user ON vk_issued(user_password)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_identities_user ON identities(user_id)")

        # Индексы для быстрого поиска (sync_panel_worker, sub_id lookups)
        await db.execute("CREATE INDEX IF NOT EXISTS idx_customers_wdtt_password ON customers(wdtt_password)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_customers_sub_id ON customers(sub_id)")
        await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_customers_sub_token ON customers(sub_token)")
        # Воркеры напоминаний/истечения и автопродления фильтруют по expires_at
        await db.execute("CREATE INDEX IF NOT EXISTS idx_customers_expires ON customers(expires_at)")
        # Личные кабинеты и webhook часто выбирают платежи по пользователю/статусу
        await db.execute("CREATE INDEX IF NOT EXISTS idx_payments_telegram ON payments(telegram_id, created_at)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_payments_status ON payments(status, created_at)")
        # Этап 1 (нагрузка): выборка ноды клиента, сверка выдач и отчёты по оплатам
        await db.execute("CREATE INDEX IF NOT EXISTS idx_customers_server ON customers(server_id)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_payments_paid_at ON payments(paid_at)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_fulfillments_status ON fulfillments(status)")

        # Таблицы сайта (личный кабинет): аккаунты и коды привязки Telegram
        await db.executescript(
        """
        CREATE TABLE IF NOT EXISTS site_users (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        email          TEXT NOT NULL UNIQUE,
        username       TEXT,
        password_hash  TEXT NOT NULL,
        telegram_id    INTEGER UNIQUE,
        referral_code  TEXT NOT NULL UNIQUE,
        created_at     INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS site_sessions (
        session_id TEXT PRIMARY KEY,
        site_user_id INTEGER NOT NULL,
        email TEXT,
        username TEXT,
        telegram_id INTEGER,
        created_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_site_sessions_expiry ON site_sessions(expires_at);

        CREATE TABLE IF NOT EXISTS bind_codes (
        code         TEXT PRIMARY KEY,
        site_user_id INTEGER NOT NULL,
        created_at   INTEGER NOT NULL,
        used         INTEGER NOT NULL DEFAULT 0
        );
        """
        )
        # Запросы на вход на сайт через Telegram (deep-link t.me/<bot>?start=web_login_<code>)
        await db.execute(
        """
        CREATE TABLE IF NOT EXISTS login_requests (
        code       TEXT PRIMARY KEY,
        telegram_id INTEGER,
        username   TEXT,
        created_at INTEGER NOT NULL,
        used       INTEGER NOT NULL DEFAULT 0
        );
        """
        )
        await db.execute("CREATE INDEX IF NOT EXISTS idx_site_users_telegram ON site_users(telegram_id)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_bind_codes_site ON bind_codes(site_user_id)")

        # Таблица рефералов сайта (отдельная от тг-рефералов в таблице referrals)
        await db.executescript(
            """
            CREATE TABLE IF NOT EXISTS site_referrals (
                referred_site_user_id  INTEGER PRIMARY KEY,
                referrer_site_user_id  INTEGER NOT NULL,
                created_at             INTEGER NOT NULL,
                rewarded               INTEGER NOT NULL DEFAULT 0,
                rewarded_at            INTEGER
            );
            """
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_site_referrals_referrer ON site_referrals(referrer_site_user_id)"
        )

        # Динамические администраторы (назначаются через админ-панель: по TG ID или ссылкой-приглашением)
        await db.executescript(
            """
            CREATE TABLE IF NOT EXISTS admins (
                telegram_id INTEGER PRIMARY KEY,
                added_by    INTEGER,
                source      TEXT NOT NULL DEFAULT 'manual',  -- manual | invite
                created_at  INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS admin_invites (
                code        TEXT PRIMARY KEY,
                created_by  INTEGER,
                created_at  INTEGER NOT NULL,
                used        INTEGER NOT NULL DEFAULT 0,
                used_by     INTEGER
            );
            CREATE TABLE IF NOT EXISTS settings (
                key        TEXT PRIMARY KEY,
                value      TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS user_connections (
                telegram_id INTEGER PRIMARY KEY,
                aivpn_server TEXT NOT NULL DEFAULT '',
                of_transport TEXT NOT NULL DEFAULT 'yandex',
                of_url       TEXT NOT NULL DEFAULT '',
                of_secret    TEXT NOT NULL DEFAULT '',
                of_inbound   TEXT NOT NULL DEFAULT 'socks5',
                of_codec     TEXT NOT NULL DEFAULT 'batched',
                updated_at   INTEGER NOT NULL DEFAULT 0
            );
            """
        )
    await _refresh_admin_cache()


        # ---------- payments ----------

async def save_site_session(session_id: str, session: dict, expires_at: int,
                            max_sessions: int) -> None:
    if max_sessions < 1:
        raise ValueError("max_sessions must be positive")
    now = int(time.time())
    async with conn() as db:
        await db.execute("DELETE FROM site_sessions WHERE expires_at <= ?", (now,))
        await db.execute(
            "INSERT OR REPLACE INTO site_sessions "
            "(session_id, site_user_id, email, username, telegram_id, created_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (session_id, int(session["site_user_id"]), session.get("email"),
             session.get("username"), session.get("telegram_id"),
             int(session["created"]), int(expires_at)),
        )
        cur = await db.execute("SELECT COUNT(*) AS count FROM site_sessions")
        excess = int((await cur.fetchone())["count"]) - max_sessions
        if excess > 0:
            await db.execute(
                "DELETE FROM site_sessions WHERE session_id IN "
                "(SELECT session_id FROM site_sessions ORDER BY created_at ASC LIMIT ?)",
                (excess,),
            )


async def get_site_session(session_id: str) -> dict | None:
    now = int(time.time())
    async with conn() as db:
        cur = await db.execute(
            "SELECT site_user_id, email, username, telegram_id, created_at "
            "FROM site_sessions WHERE session_id = ? AND expires_at > ?",
            (session_id, now),
        )
        row = await cur.fetchone()
        if row:
            return dict(row)
        await db.execute("DELETE FROM site_sessions WHERE session_id = ?", (session_id,))
        return None


async def delete_site_session(session_id: str) -> None:
    async with conn() as db:
        await db.execute("DELETE FROM site_sessions WHERE session_id = ?", (session_id,))


async def prune_site_sessions(max_sessions: int) -> int:
    if max_sessions < 1:
        raise ValueError("max_sessions must be positive")
    now = int(time.time())
    async with conn() as db:
        cur = await db.execute("DELETE FROM site_sessions WHERE expires_at <= ?", (now,))
        removed = cur.rowcount or 0
        cur = await db.execute("SELECT COUNT(*) AS count FROM site_sessions")
        excess = int((await cur.fetchone())["count"]) - max_sessions
        if excess > 0:
            cur = await db.execute(
                "DELETE FROM site_sessions WHERE session_id IN "
                "(SELECT session_id FROM site_sessions ORDER BY created_at ASC LIMIT ?)",
                (excess,),
            )
            removed += cur.rowcount or 0
        return removed

async def add_payment(telegram_id: int, username: str | None, payment_id: str,
                      plan_id: str, amount: str) -> None:
    async with conn() as db:
        await db.execute(
            "INSERT OR IGNORE INTO payments (telegram_id, username, payment_id, plan_id, amount, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'pending', ?)",
            (telegram_id, username, payment_id, plan_id, amount, int(time.time())),
        )


async def get_payment(payment_id: str) -> dict | None:
    async with conn() as db:
        cur = await db.execute("SELECT * FROM payments WHERE payment_id = ?", (payment_id,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def list_payments(telegram_id: int, limit: int = 20) -> list[dict]:
    """Последние платежи пользователя (новые сверху)."""
    async with conn() as db:
        cur = await db.execute(
            "SELECT * FROM payments WHERE telegram_id = ? ORDER BY created_at DESC LIMIT ?",
            (telegram_id, limit),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def set_payment_status(payment_id: str, status: str, paid_at: int | None = None) -> None:
    async with conn() as db:
        await db.execute(
            "UPDATE payments SET status = ?, paid_at = COALESCE(?, paid_at) WHERE payment_id = ?",
            (status, paid_at, payment_id),
        )


# ---------- журнал выдачи (fulfillments): F05/F07 ----------

async def start_fulfillment(payment_id: str, telegram_id: int, plan_id: str,
                            target_expires: int) -> dict | None:
    """Атомарно резервирует выдачу за платёж (INSERT OR IGNORE) — повторный вызов
    вернёт ту же запись с ИСХОДНЫМ target_expires (дни не прибавятся дважды).
    """
    async with conn() as db:
        await db.execute(
            "INSERT OR IGNORE INTO fulfillments (payment_id, telegram_id, plan_id, target_expires, status, created_at) "
            "VALUES (?, ?, ?, ?, 'processing', ?)",
            (payment_id, int(telegram_id), plan_id, int(target_expires), int(time.time())),
        )
        row = await (await db.execute(
            "SELECT * FROM fulfillments WHERE payment_id = ?", (payment_id,)
        )).fetchone()
        return dict(row) if row else None


async def get_fulfillment(payment_id: str) -> dict | None:
    async with conn() as db:
        row = await (await db.execute(
            "SELECT * FROM fulfillments WHERE payment_id = ?", (payment_id,)
        )).fetchone()
        return dict(row) if row else None


async def finish_fulfillment(payment_id: str, ok: bool) -> None:
    async with conn() as db:
        await db.execute(
            "UPDATE fulfillments SET status = ?, applied_at = ? WHERE payment_id = ?",
            ("applied" if ok else "failed", int(time.time()), payment_id),
        )


async def reset_stale_fulfillments() -> int:
    """При старте: 'processing' записи — это падение между резервированием и
    применением. Сбрасываем в 'pending', чтобы poller применил их ровно один раз.
    """
    async with conn() as db:
        cur = await db.execute(
            "UPDATE fulfillments SET status = 'pending' WHERE status = 'processing'"
        )
        return cur.rowcount or 0


async def get_pending_payments(max_age_days: int = 7) -> list[dict]:
    """Неоплаченные ('pending') и оплаченные, но не выданные ('paid') платежи.

    Статусы: pending -> paid (деньги получены) -> fulfilled (доступ выдан);
    cancelled — платёж отменён клиентом/ЮKassa.

    Свежие ('paid') — всегда; старые 'pending' не старше max_age_days
    (заброшенные корзины не должны грузить API ЮKassa вечно).
    """
    cutoff = int(time.time()) - max_age_days * 86400
    async with conn() as db:
        cur = await db.execute(
            "SELECT * FROM payments WHERE (status = 'paid') OR "
            "(status = 'pending' AND created_at > ?)",
            (cutoff,),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


# ---------- customers ----------

async def get_customer(telegram_id: int) -> dict | None:
    async with conn() as db:
        cur = await db.execute("SELECT * FROM customers WHERE telegram_id = ?", (telegram_id,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def get_customer_by_sub_token(sub_token: str) -> dict | None:
    async with conn() as db:
        cur = await db.execute("SELECT * FROM customers WHERE sub_token = ?", (sub_token,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def get_customer_by_subscription_token(token: str) -> dict | None:
    async with conn() as db:
        cur = await db.execute(
            "SELECT * FROM customers WHERE sub_token = ? OR sub_id = ? "
            "ORDER BY CASE WHEN sub_token = ? THEN 0 ELSE 1 END LIMIT 1",
            (token, token, token),
        )
        row = await cur.fetchone()
        return dict(row) if row else None


# ---------- identities: (provider, subject) -> user_id (F01) ----------

async def get_identity(provider: str, subject: str) -> dict | None:
    """Запись identities по (provider, subject) или None."""
    async with conn() as db:
        row = await (await db.execute(
            "SELECT * FROM identities WHERE provider = ? AND subject = ?",
            (provider, subject),
        )).fetchone()
        return dict(row) if row else None


async def add_identity(provider: str, subject: str, user_id: int) -> bool:
    """Привязывает идентичность к user_id.

    Возвращает False, если (provider, subject) уже привязан к ДРУГОМУ
    user_id — тогда склейка аккаунтов НЕ выполняется автоматически (F01),
    нужен ручной разбор. При совпадении user_id — True (идемпотентно).
    """
    async with conn() as db:
        row = await (await db.execute(
            "SELECT user_id FROM identities WHERE provider = ? AND subject = ?",
            (provider, subject),
        )).fetchone()
        if row:
            return int(row["user_id"]) == int(user_id)
        await db.execute(
            "INSERT INTO identities (provider, subject, user_id, created_at) VALUES (?, ?, ?, ?)",
            (provider, subject, int(user_id), int(time.time())),
        )
        return True


async def list_identities(user_id: int) -> list[dict]:
    async with conn() as db:
        rows = await (await db.execute(
            "SELECT provider, subject, created_at FROM identities WHERE user_id = ? ORDER BY created_at",
            (int(user_id),),
        )).fetchall()
        return [dict(r) for r in rows]


async def set_customer_email(telegram_id: int, email: str) -> bool:
    """Записывает email в customers.

    False, если за этим telegram_id уже закреплён ДРУГОЙ email —
    это коллизия хеш-uid (F01), аккаунты не склеиваем, нужен ручной разбор.
    """
    email = (email or "").strip().lower()
    async with conn() as db:
        row = await (await db.execute(
            "SELECT email FROM customers WHERE telegram_id = ?", (telegram_id,)
        )).fetchone()
        if row is None:
            await db.execute(
                "INSERT OR IGNORE INTO customers (telegram_id, email, expires_at, created_at, sub_token) "
                "VALUES (?, ?, 0, ?, ?)",
                (telegram_id, email, int(time.time()), secrets.token_urlsafe(24)),
            )
            return True
        cur_email = (row["email"] or "").strip().lower()
        if cur_email and cur_email != email:
            return False
        await db.execute("UPDATE customers SET email = ? WHERE telegram_id = ?", (email, telegram_id))
        return True


async def upsert_customer(telegram_id: int, wdtt_password: str, expires_at: int,
                          plan_id: str | None, server_id: int | None = None,
                          username: str | None = None, sub_id: str | None = None) -> str:
    async with conn() as db:
        await db.execute(
            """
            INSERT INTO customers
                (telegram_id, username, wdtt_password, expires_at, plan_id, server_id, sub_id, sub_token, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                username      = COALESCE(excluded.username, customers.username),
                wdtt_password = excluded.wdtt_password,
                expires_at    = excluded.expires_at,
                plan_id       = excluded.plan_id,
                server_id     = excluded.server_id,
                sub_id        = COALESCE(excluded.sub_id, customers.sub_id),
                sub_token     = COALESCE(customers.sub_token, excluded.sub_token),
                -- Сбрасываем метки напоминаний только при реальной смене срока
                -- или тарифа (продление/новый ключ). Иначе sync_panel_worker,
                -- вызываемый каждый час, стирал бы их и напоминания не уходили.
                reminder_sent = CASE
                    WHEN customers.expires_at = excluded.expires_at
                     AND COALESCE(customers.plan_id, '') = COALESCE(excluded.plan_id, '')
                    THEN customers.reminder_sent
                    ELSE 0 END,
                traffic_notified = CASE
                    WHEN customers.expires_at = excluded.expires_at
                     AND COALESCE(customers.plan_id, '') = COALESCE(excluded.plan_id, '')
                    THEN customers.traffic_notified
                    ELSE 0 END
            """,
            (
                telegram_id,
                username,
                wdtt_password,
                expires_at,
                plan_id,
                server_id,
                sub_id,
                secrets.token_urlsafe(24),
                int(time.time()),
            ),
        )
        row = await (await db.execute(
            "SELECT sub_token FROM customers WHERE telegram_id = ?", (telegram_id,)
        )).fetchone()
        return str(row["sub_token"])


async def clear_customer(telegram_id: int) -> None:
    async with conn() as db:
        await db.execute(
            "UPDATE customers SET wdtt_password = NULL, expires_at = 0, plan_id = NULL, "
            "reminder_sent = 0, traffic_notified = 0 WHERE telegram_id = ?",
            (telegram_id,),
        )


async def set_customer_vless_uuid(telegram_id: int, vless_uuid: str) -> None:
    """Сохраняет персональный UUID клиента для VLESS."""
    async with conn() as db:
        await db.execute(
            "UPDATE customers SET vless_uuid = ? WHERE telegram_id = ?",
            ((vless_uuid or "").strip(), telegram_id),
        )


async def ensure_customer_uuid(telegram_id: int) -> str | None:
    """Вернуть личный UUID клиента, создав его при первом обращении.

    Один и тот же UUID используется на всех VLESS-нодах клиента (основной
    Reality, RU entry, RU exit). UPDATE с условием на пустое значение делает
    гонку двух воркеров безопасной: второй увидит уже записанный UUID.
    """
    if not int(telegram_id or 0):
        return None
    async with conn() as db:
        cur = await db.execute(
            "SELECT vless_uuid FROM customers WHERE telegram_id = ?", (int(telegram_id),)
        )
        row = await cur.fetchone()
        if not row:
            return None
        existing = str(row["vless_uuid"] or "").strip()
        if existing:
            return existing
        candidate = str(uuid_module.uuid4())
        await db.execute(
            "UPDATE customers SET vless_uuid = ? "
            "WHERE telegram_id = ? AND (vless_uuid IS NULL OR TRIM(vless_uuid) = '')",
            (candidate, int(telegram_id)),
        )
        cur = await db.execute(
            "SELECT vless_uuid FROM customers WHERE telegram_id = ?", (int(telegram_id),)
        )
        row = await cur.fetchone()
        value = str(row["vless_uuid"] or "").strip() if row else ""
        return value or None


async def list_active_customer_uuids(now: int | None = None) -> list[dict]:
    """Личные UUID только активных клиентов: срок выше ``now``, не на паузе."""
    import time as _time

    now = int(now if now is not None else _time.time())
    async with conn() as db:
        cur = await db.execute(
            "SELECT telegram_id, vless_uuid FROM customers "
            "WHERE expires_at > ? AND COALESCE(is_paused, 0) = 0 "
            "AND vless_uuid IS NOT NULL AND TRIM(vless_uuid) != '' "
            "ORDER BY telegram_id",
            (now,),
        )
        rows = await cur.fetchall()
    return [
        {"telegram_id": int(row["telegram_id"]), "vless_uuid": str(row["vless_uuid"]).strip()}
        for row in rows
    ]


async def set_customer_profiles(
    telegram_id: int,
    *,
    vless_profile: str | None = None,
    openflux_profile: str | None = None,
) -> None:
    """Ленивый провижининг: сохраняет профили VLESS/OpenFlux клиента (expires_at не меняется)."""
    async with conn() as db:
        if vless_profile is not None:
            await db.execute(
                "UPDATE customers SET vless_profile = ? WHERE telegram_id = ?",
                (vless_profile.strip(), telegram_id),
            )
        if openflux_profile is not None:
            await db.execute(
                "UPDATE customers SET openflux_profile = ? WHERE telegram_id = ?",
                (openflux_profile.strip(), telegram_id),
            )


async def clear_customer_vless_uuid(telegram_id: int) -> None:
    """Сбрасывает персональный UUID клиента (доступ отозван)."""
    async with conn() as db:
        await db.execute(
            "UPDATE customers SET vless_uuid = NULL WHERE telegram_id = ?",
            (telegram_id,),
        )


# ---------- автопродление подписки ----------

async def set_auto_renew(telegram_id: int, auto_renew: bool, notify_hours: int = 0) -> None:
    """Включает/выключает автопродление и порог уведомления о списании (часы, 0 = не уведомлять)."""
    async with conn() as db:
        await db.execute(
            "UPDATE customers SET auto_renew = ?, notify_hours = ? WHERE telegram_id = ?",
            (1 if auto_renew else 0, max(0, int(notify_hours)), telegram_id),
        )


async def get_auto_renew_settings(telegram_id: int) -> dict:
    async with conn() as db:
        row = await (await db.execute(
            "SELECT auto_renew, notify_hours, payment_method_id FROM customers WHERE telegram_id = ?",
            (telegram_id,),
        )).fetchone()
    if not row:
        return {"auto_renew": False, "notify_hours": 0, "has_payment_method": False}
    return {
        "auto_renew": bool(row["auto_renew"]),
        "notify_hours": int(row["notify_hours"] or 0),
        "has_payment_method": bool(row["payment_method_id"]),
    }


async def set_payment_method(telegram_id: int, payment_method_id: str | None) -> None:
    async with conn() as db:
        await db.execute(
            "UPDATE customers SET payment_method_id = ? WHERE telegram_id = ?",
            (payment_method_id, telegram_id),
        )


# ---------- user_connections (ссылки подключения по аккаунту) ----------

DEFAULT_USER_CONNECTIONS = {
    "aivpn_server": "",
    "of_transport": "yandex",
    "of_url": "",
    "of_secret": "",
    "of_inbound": "socks5",
    "of_codec": "batched",
}


async def get_user_connections(telegram_id: int) -> dict:
    """Настройки подключения пользователя (AIVPN-сервер, параметры OpenFlux)."""
    async with conn() as db:
        row = await (await db.execute(
            "SELECT * FROM user_connections WHERE telegram_id = ?", (telegram_id,)
        )).fetchone()
    if not row:
        return dict(DEFAULT_USER_CONNECTIONS)
    out = dict(DEFAULT_USER_CONNECTIONS)
    for key in DEFAULT_USER_CONNECTIONS:
        val = row[key]
        if val is not None:
            out[key] = val
    return out


async def set_user_connections(telegram_id: int, **fields) -> dict:
    """Сохраняет настройки подключения пользователя. Возвращает итоговые значения."""
    allowed = set(DEFAULT_USER_CONNECTIONS)
    data = {k: str(v) for k, v in fields.items() if k in allowed}
    current = await get_user_connections(telegram_id)
    current.update(data)
    async with conn() as db:
        await db.execute(
            """INSERT INTO user_connections
                   (telegram_id, aivpn_server, of_transport, of_url, of_secret, of_inbound, of_codec, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(telegram_id) DO UPDATE SET
                   aivpn_server = excluded.aivpn_server,
                   of_transport = excluded.of_transport,
                   of_url       = excluded.of_url,
                   of_secret    = excluded.of_secret,
                   of_inbound   = excluded.of_inbound,
                   of_codec     = excluded.of_codec,
                   updated_at   = excluded.updated_at""",
            (telegram_id, current["aivpn_server"], current["of_transport"],
             current["of_url"], current["of_secret"], current["of_inbound"],
             current["of_codec"], int(time.time())),
        )
    return current


async def list_autorenew_customers() -> list[dict]:
    """Активные клиенты с включённым автопродлением и сохранённым способом оплаты."""
    async with conn() as db:
        rows = await (await db.execute(
            "SELECT * FROM customers WHERE auto_renew = 1 AND payment_method_id IS NOT NULL "
            "AND wdtt_password IS NOT NULL AND expires_at > 0"
        )).fetchall()
    return [dict(r) for r in rows]


async def mark_renew_notified(telegram_id: int) -> None:
    async with conn() as db:
        await db.execute("UPDATE customers SET renew_notified = 1 WHERE telegram_id = ?", (telegram_id,))


async def clear_renew_notified(telegram_id: int) -> None:
    async with conn() as db:
        await db.execute("UPDATE customers SET renew_notified = 0 WHERE telegram_id = ?", (telegram_id,))


# ---------- защита от повторного списания (автопродление) ----------

async def get_renew_charge(telegram_id: int) -> dict | None:
    """Состояние последней попытки списания по автопродлению."""
    async with conn() as db:
        row = await (await db.execute(
            "SELECT renew_charge_exp, renew_charge_at, renew_charge_payment_id "
            "FROM customers WHERE telegram_id = ?", (telegram_id,)
        )).fetchone()
    return dict(row) if row else None


async def mark_renew_charge(telegram_id: int, expires_at: int, payment_id: str | None = None) -> None:
    """Фиксирует попытку списания за конкретный срок подписки.

    payment_id=None — попытка без созданного платежа (ошибка сети/карты).
    """
    async with conn() as db:
        await db.execute(
            "UPDATE customers SET renew_charge_exp = ?, renew_charge_at = ?, "
            "renew_charge_payment_id = COALESCE(?, renew_charge_payment_id) WHERE telegram_id = ?",
            (int(expires_at), int(time.time()), payment_id, telegram_id),
        )


async def clear_renew_charge(telegram_id: int) -> None:
    """Сбрасывает метку списания (например, после успешного продления)."""
    async with conn() as db:
        await db.execute(
            "UPDATE customers SET renew_charge_exp = 0, renew_charge_at = 0, "
            "renew_charge_payment_id = NULL WHERE telegram_id = ?", (telegram_id,)
        )


async def get_expired_customers() -> list[dict]:
    now = int(time.time())
    async with conn() as db:
        cur = await db.execute(
            "SELECT * FROM customers WHERE wdtt_password IS NOT NULL AND expires_at > 0 AND expires_at <= ?",
            (now,),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def get_active_customers() -> list[dict]:
    now = int(time.time())
    async with conn() as db:
        cur = await db.execute(
            "SELECT * FROM customers WHERE wdtt_password IS NOT NULL AND expires_at > ? ORDER BY expires_at",
            (now,),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def claim_reminder(telegram_id: int, days: int) -> bool:
    """Отметить напоминание «за N дней» отправленным.

    Битовая маска в customers.reminder_sent (бит 1 << N). True — отправлено впервые.
    """
    async with conn() as db:
        cur = await db.execute(
            "UPDATE customers SET reminder_sent = reminder_sent | (1 << ?) "
            "WHERE telegram_id = ? AND wdtt_password IS NOT NULL AND (reminder_sent & (1 << ?)) = 0",
            (days, telegram_id, days),
        )
        return cur.rowcount == 1


async def claim_traffic_notice(telegram_id: int) -> bool:
    """Пометить предупреждение «мало трафика» отправленным. True — отправлено впервые."""
    async with conn() as db:
        cur = await db.execute(
            "UPDATE customers SET traffic_notified = 1 "
            "WHERE telegram_id = ? AND wdtt_password IS NOT NULL AND traffic_notified = 0",
            (telegram_id,),
        )
        return cur.rowcount == 1


async def get_all_customers() -> list[dict]:
    async with conn() as db:
        cur = await db.execute("SELECT * FROM customers ORDER BY created_at DESC")
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def get_customer_by_password(wdtt_password: str) -> dict | None:
    """Быстрый поиск клиента по паролю панели (использует индекс idx_customers_wdtt_password)."""
    async with conn() as db:
        cur = await db.execute("SELECT * FROM customers WHERE wdtt_password = ?", (wdtt_password,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def get_customers_without_sub_id() -> list[dict]:
    """Активные клиенты без sub_id (для миграции Subscription Proxy)."""
    async with conn() as db:
        cur = await db.execute(
            "SELECT * FROM customers WHERE wdtt_password IS NOT NULL "
            "AND (sub_id IS NULL OR sub_id = '')"
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def set_customer_sub_id(telegram_id: int, sub_id: str) -> None:
    async with conn() as db:
        await db.execute(
            "UPDATE customers SET sub_id = ? WHERE telegram_id = ?",
            (sub_id, telegram_id),
        )


# ---------- trial ----------

async def has_used_trial(telegram_id: int) -> bool:
    async with conn() as db:
        cur = await db.execute("SELECT 1 FROM trials WHERE telegram_id = ?", (telegram_id,))
        return await cur.fetchone() is not None


async def claim_trial(telegram_id: int) -> bool:
    """Атомарно занять слот пробного периода.

    Возвращает True, если слот успешно занят и пробный период можно выдавать;
    False, если пользователь уже получал пробный период (занят раньше).
    """
    async with conn() as db:
        cur = await db.execute(
            "INSERT OR IGNORE INTO trials (telegram_id, used_at) VALUES (?, ?)",
            (telegram_id, int(time.time())),
        )
        await db.commit()
        return cur.rowcount > 0


async def release_trial(telegram_id: int) -> None:
    """Освободить слот (если выдача провалилась после claim)."""
    async with conn() as db:
        await db.execute("DELETE FROM trials WHERE telegram_id = ?", (telegram_id,))


async def mark_trial_used(telegram_id: int) -> None:
    async with conn() as db:
        await db.execute(
            "INSERT OR IGNORE INTO trials (telegram_id, used_at) VALUES (?, ?)",
            (telegram_id, int(time.time())),
        )


# ---------- referrals ----------

async def add_referral(referred_id: int, referrer_id: int) -> None:
    async with conn() as db:
        await db.execute(
            "INSERT OR IGNORE INTO referrals (referred_id, referrer_id, created_at, rewarded) "
            "VALUES (?, ?, ?, 0)",
            (referred_id, referrer_id, int(time.time())),
        )


async def claim_referral_reward(referred_id: int) -> int | None:
    """Возвращает referrer_id первого необработанного реферала (или None).

    Не помечает реферала вознаграждённым: пометка ставится mark_referral_rewarded
    только после фактического применения бонуса (иначе сбой применения
    привёл бы к потере бонуса навсегда).
    """
    async with conn() as db:
        cur = await db.execute(
            "SELECT referrer_id, rewarded FROM referrals WHERE referred_id = ?", (referred_id,)
        )
        row = await cur.fetchone()
        if not row or row["rewarded"]:
            return None
        return row["referrer_id"]


async def mark_referral_rewarded(referred_id: int) -> bool:
    """Атомарно помечает реферала вознаграждённым (только если ещё не помечен)."""
    async with conn() as db:
        cur = await db.execute(
            "UPDATE referrals SET rewarded = 1, rewarded_at = ? "
            "WHERE referred_id = ? AND rewarded = 0",
            (int(time.time()), referred_id),
        )
        return cur.rowcount > 0


async def get_referrals_count(referrer_id: int) -> int:
    async with conn() as db:
        cur = await db.execute(
            "SELECT COUNT(*) c FROM referrals WHERE referrer_id = ?", (referrer_id,)
        )
        row = await cur.fetchone()
        return int(row["c"]) if row else 0


async def get_total_referrals() -> int:
    async with conn() as db:
        cur = await db.execute("SELECT COUNT(*) c FROM referrals")
        row = await cur.fetchone()
        return int(row["c"]) if row else 0


async def get_site_user_by_email(email: str) -> dict | None:
    async with conn() as db:
        cur = await db.execute("SELECT * FROM site_users WHERE email = ?", (email,))
        row = await cur.fetchone()
        return dict(row) if row else None


# ---------- сайт-рефералы (отдельно от тг-рефералов) ----------

def generate_referral_code(length: int = 8) -> str:
    return secrets.token_urlsafe(length)[:length]


async def add_site_referral(referred_site_user_id: int, referrer_site_user_id: int) -> None:
    async with conn() as db:
        await db.execute(
            "INSERT OR IGNORE INTO site_referrals "
            "(referred_site_user_id, referrer_site_user_id, created_at, rewarded) "
            "VALUES (?, ?, ?, 0)",
            (referred_site_user_id, referrer_site_user_id, int(time.time())),
        )


async def get_site_referrals_count(site_user_id: int) -> int:
    async with conn() as db:
        cur = await db.execute(
            "SELECT COUNT(*) c FROM site_referrals WHERE referrer_site_user_id = ?",
            (site_user_id,),
        )
        row = await cur.fetchone()
        return int(row["c"]) if row else 0


async def get_site_user_by_referral_code(referral_code: str) -> dict | None:
    async with conn() as db:
        cur = await db.execute(
            "SELECT * FROM site_users WHERE referral_code = ?", (referral_code,)
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def bind_site_telegram(site_user_id: int, telegram_id: int) -> str:
    """Атомарно связывает сайт-аккаунт с Telegram и переносит его данные.

    Возвращает ``bound`` или код причины отказа. Если у обоих аккаунтов уже
    есть данные подписки, платежей или пробного периода, привязка отменяется.
    """
    site_user_id = int(site_user_id)
    telegram_id = int(telegram_id)
    old_id = -abs(site_user_id)

    async with conn() as db:
        await db.execute("BEGIN IMMEDIATE")
        site_user = await (await db.execute(
            "SELECT id, email, telegram_id FROM site_users WHERE id = ?",
            (site_user_id,),
        )).fetchone()
        if not site_user:
            return "site_user_not_found"
        already_bound = site_user["telegram_id"] is not None
        if already_bound and int(site_user["telegram_id"]) != telegram_id:
            return "site_already_linked"
        other_site_user = await (await db.execute(
            "SELECT id FROM site_users WHERE telegram_id = ? AND id != ?",
            (telegram_id, site_user_id),
        )).fetchone()
        if other_site_user:
            return "telegram_already_linked"

        email = str(site_user["email"] or "").strip().lower()
        email_identity = None
        if email:
            email_identity = await (await db.execute(
                "SELECT user_id FROM identities WHERE provider = 'email' AND subject = ?",
                (email,),
            )).fetchone()
        telegram_identity = await (await db.execute(
            "SELECT user_id FROM identities WHERE provider = 'telegram' AND subject = ?",
            (str(telegram_id),),
        )).fetchone()
        if telegram_identity and int(telegram_identity["user_id"]) != telegram_id:
            return "identity_conflict"

        source_ids = {old_id}
        if email_identity and int(email_identity["user_id"]) != telegram_id:
            source_ids.add(int(email_identity["user_id"]))

        async def has_account_data(user_id: int) -> bool:
            customer = await (await db.execute(
                "SELECT wdtt_password, expires_at, plan_id, server_id, sub_id, "
                "auto_renew, notify_hours, payment_method_id, renew_notified, "
                "renew_charge_exp, renew_charge_at, renew_charge_payment_id, "
                "reminder_sent, traffic_notified, notify_tg_id "
                "FROM customers WHERE telegram_id = ?",
                (user_id,),
            )).fetchone()
            if customer and any((
                customer["wdtt_password"],
                int(customer["expires_at"] or 0) > 0,
                customer["plan_id"],
                customer["server_id"],
                customer["sub_id"],
                int(customer["auto_renew"] or 0) != 0,
                int(customer["notify_hours"] or 0) != 0,
                customer["payment_method_id"],
                int(customer["renew_notified"] or 0) != 0,
                int(customer["renew_charge_exp"] or 0) != 0,
                int(customer["renew_charge_at"] or 0) != 0,
                customer["renew_charge_payment_id"],
                int(customer["reminder_sent"] or 0) != 0,
                int(customer["traffic_notified"] or 0) != 0,
                customer["notify_tg_id"],
            )):
                return True
            for table, condition in (
                ("payments", "status = 'paid'"),
                ("fulfillments", "status IN ('processing', 'pending', 'applied')"),
            ):
                row = await (await db.execute(
                    f"SELECT 1 FROM {table} WHERE telegram_id = ? AND {condition} LIMIT 1",
                    (user_id,),
                )).fetchone()
                if row:
                    return True
            row = await (await db.execute(
                "SELECT 1 FROM trials WHERE telegram_id = ? LIMIT 1", (user_id,)
            )).fetchone()
            return row is not None

        populated_ids = {
            user_id for user_id in source_ids | {telegram_id}
            if await has_account_data(user_id)
        }
        if len(populated_ids) > 1:
            return "data_conflict"

        for source_id in source_ids:
            if source_id == telegram_id:
                continue
            source_customer = await (await db.execute(
                "SELECT 1 FROM customers WHERE telegram_id = ?", (source_id,)
            )).fetchone()
            target_customer = await (await db.execute(
                "SELECT 1 FROM customers WHERE telegram_id = ?", (telegram_id,)
            )).fetchone()
            if source_customer and not target_customer:
                await db.execute(
                    "UPDATE customers SET telegram_id = ? WHERE telegram_id = ?",
                    (telegram_id, source_id),
                )
            elif source_customer and target_customer:
                source_has_data = await has_account_data(source_id)
                target_has_data = await has_account_data(telegram_id)
                if source_has_data and not target_has_data:
                    await db.execute("DELETE FROM customers WHERE telegram_id = ?", (telegram_id,))
                    await db.execute(
                        "UPDATE customers SET telegram_id = ? WHERE telegram_id = ?",
                        (telegram_id, source_id),
                    )
            await db.execute(
                "UPDATE payments SET telegram_id = ? WHERE telegram_id = ?",
                (telegram_id, source_id),
            )
            await db.execute(
                "UPDATE fulfillments SET telegram_id = ? WHERE telegram_id = ?",
                (telegram_id, source_id),
            )
            source_trial = await (await db.execute(
                "SELECT used_at FROM trials WHERE telegram_id = ?", (source_id,)
            )).fetchone()
            if source_trial:
                await db.execute(
                    "INSERT OR IGNORE INTO trials (telegram_id, used_at) VALUES (?, ?)",
                    (telegram_id, source_trial["used_at"]),
                )
                await db.execute("DELETE FROM trials WHERE telegram_id = ?", (source_id,))
            await db.execute(
                "UPDATE identities SET user_id = ? WHERE user_id = ?",
                (telegram_id, source_id),
            )

        await db.execute(
            "UPDATE site_users SET telegram_id = ? WHERE id = ? AND telegram_id IS NULL",
            (telegram_id, site_user_id),
        )
        await db.execute(
            "UPDATE site_sessions SET telegram_id = ? WHERE site_user_id = ?",
            (telegram_id, site_user_id),
        )
        await db.execute(
            "INSERT OR IGNORE INTO identities (provider, subject, user_id, created_at) "
            "VALUES ('telegram', ?, ?, ?)",
            (str(telegram_id), telegram_id, int(time.time())),
        )
        if email:
            await db.execute(
                "INSERT INTO identities (provider, subject, user_id, created_at) "
                "VALUES ('email', ?, ?, ?) "
                "ON CONFLICT(provider, subject) DO UPDATE SET user_id = excluded.user_id",
                (email, telegram_id, int(time.time())),
            )
        return "already_bound" if already_bound else "bound"


# ---------- servers ----------

def encrypt_sensitive(value: str | None) -> str | None:
    if not value:
        return value
    return DataEncryptor(DB_ENCRYPTION_KEY).encrypt(value)


def _decrypt_server(server: dict) -> dict:
    encryptor = DataEncryptor(DB_ENCRYPTION_KEY)
    for field in ("password", "ssh_password"):
        server[field] = encryptor.decrypt(server.get(field))
    return server


async def add_server(name: str, base_url: str, username: str, password: str,
                     verify_ssl: bool = False,
                     ssh_host: str | None = None, ssh_port: int | None = None,
                     ssh_user: str | None = None, ssh_password: str | None = None) -> int:
    async with conn() as db:
        cur = await db.execute(
            "INSERT INTO servers (name, base_url, username, password, verify_ssl, created_at,"
            " ssh_host, ssh_port, ssh_user, ssh_password) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
            (name, base_url, username, encrypt_sensitive(password), 1 if verify_ssl else 0,
             int(time.time()), ssh_host, ssh_port, ssh_user, encrypt_sensitive(ssh_password)),
        )
        row = await cur.fetchone()
        return int(row["id"])


async def list_servers() -> list[dict]:
    async with conn() as db:
        cur = await db.execute("SELECT * FROM servers ORDER BY id")
        rows = await cur.fetchall()
        return [_decrypt_server(dict(row)) for row in rows]


async def get_server(server_id: int) -> dict | None:
    async with conn() as db:
        cur = await db.execute("SELECT * FROM servers WHERE id = ?", (server_id,))
        row = await cur.fetchone()
        return _decrypt_server(dict(row)) if row else None


# Флаги напоминаний об аренде: whitelist для динамического UPDATE.
_RENT_FLAGS = {"rent_notified_5d", "rent_notified_1d"}


async def set_server_rent(
    server_id: int,
    paid_until: str | None,
    monthly_cost_rub: float = 0.0,
) -> bool:
    """Записать срок оплаты VPS. Новый срок сбрасывает флаги напоминаний."""
    async with conn() as db:
        cur = await db.execute(
            "UPDATE servers SET paid_until = ?, monthly_cost_rub = ?, "
            "rent_notified_5d = 0, rent_notified_1d = 0 WHERE id = ?",
            (paid_until, float(monthly_cost_rub or 0.0), int(server_id)),
        )
        return cur.rowcount > 0


async def list_server_rents() -> list[dict]:
    """Все ноды с полями аренды (без секретов панели)."""
    async with conn() as db:
        cur = await db.execute(
            "SELECT id, name, base_url, paid_until, monthly_cost_rub, "
            "rent_notified_5d, rent_notified_1d FROM servers ORDER BY id"
        )
        return [dict(row) for row in await cur.fetchall()]


async def mark_server_rent_notified(server_id: int, flag: str) -> None:
    if flag not in _RENT_FLAGS:
        raise ValueError(f"unknown rent flag: {flag}")
    async with conn() as db:
        await db.execute(
            f"UPDATE servers SET {flag} = 1 WHERE id = ?",  # noqa: S608 — flag из whitelist
            (int(server_id),),
        )


async def delete_server(server_id: int) -> None:
    async with conn() as db:
        await db.execute("DELETE FROM servers WHERE id = ?", (server_id,))


async def server_active_counts() -> dict[int, int]:
    now = int(time.time())
    async with conn() as db:
        cur = await db.execute(
            "SELECT server_id, COUNT(*) c FROM customers "
            "WHERE wdtt_password IS NOT NULL AND expires_at > ? AND server_id IS NOT NULL "
            "GROUP BY server_id",
            (now,),
        )
        rows = await cur.fetchall()
        return {row["server_id"]: int(row["c"]) for row in rows}


async def backfill_customer_servers(server_id: int) -> None:
    async with conn() as db:
        await db.execute(
            "UPDATE customers SET server_id = ? "
            "WHERE server_id IS NULL AND wdtt_password IS NOT NULL",
            (server_id,),
        )


async def migrate_customers_server(source_id: int, target_id: int) -> list[dict]:
    """Перенести активные подписки с одной ноды на другую.

    Возвращает список затронутых клиентов (telegram_id + токены), чтобы
    вызывающий код сбросил кэш подписок. Один UPDATE в транзакции conn().
    """
    now = int(time.time())
    async with conn() as db:
        cur = await db.execute(
            "SELECT telegram_id, sub_token, sub_id FROM customers "
            "WHERE server_id = ? AND wdtt_password IS NOT NULL AND expires_at > ?",
            (source_id, now),
        )
        rows = [dict(row) for row in await cur.fetchall()]
        if not rows:
            return []
        await db.execute(
            "UPDATE customers SET server_id = ? "
            "WHERE server_id = ? AND wdtt_password IS NOT NULL AND expires_at > ?",
            (target_id, source_id, now),
        )
    return rows


# ---------- VK-аккаунты и учёт выданных хешей ----------

async def add_vk_account(label: str, cookies: str) -> int:
    async with conn() as db:
        cur = await db.execute(
            "INSERT INTO vk_accounts (label, cookies, active, created_at) VALUES (?, ?, 1, ?) RETURNING id",
            (label, cookies, int(time.time())),
        )
        row = await cur.fetchone()
        return int(row["id"])


async def list_vk_accounts(active_only: bool = True) -> list[dict]:
    async with conn() as db:
        q = "SELECT * FROM vk_accounts"
        if active_only:
            q += " WHERE active = 1"
        q += " ORDER BY id"
        rows = await (await db.execute(q)).fetchall()
        return [dict(r) for r in rows]


async def get_vk_account(account_id: int) -> dict | None:
    async with conn() as db:
        row = await (await db.execute("SELECT * FROM vk_accounts WHERE id = ?", (account_id,))).fetchone()
        return dict(row) if row else None


async def delete_vk_account(account_id: int) -> None:
    async with conn() as db:
        await db.execute("UPDATE vk_accounts SET active = 0 WHERE id = ?", (account_id,))


async def record_vk_issued(server_id: int, vk_account_id: int, user_password: str, vk_hash: str) -> None:
    async with conn() as db:
        await db.execute(
            "INSERT INTO vk_issued (server_id, vk_account_id, user_password, vk_hash, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (server_id, vk_account_id, user_password, vk_hash, int(time.time())),
        )


async def vk_issued_counts(server_id: int | None = None) -> dict[int, int]:
    """Сколько хешей выдано каждым VK-аккаунтом (по серверу или всего)."""
    async with conn() as db:
        if server_id is None:
            rows = await (await db.execute(
                "SELECT vk_account_id, COUNT(*) c FROM vk_issued GROUP BY vk_account_id"
            )).fetchall()
        else:
            rows = await (await db.execute(
                "SELECT vk_account_id, COUNT(*) c FROM vk_issued WHERE server_id = ? GROUP BY vk_account_id",
                (server_id,),
            )).fetchall()
        return {int(r["vk_account_id"]): int(r["c"]) for r in rows}


async def vk_hashes_for_user(user_password: str) -> list[str]:
    async with conn() as db:
        rows = await (await db.execute(
            "SELECT vk_hash FROM vk_issued WHERE user_password = ? ORDER BY id", (user_password,)
        )).fetchall()
        return [r["vk_hash"] for r in rows]


# ---------- пул VK-токенов (v2): нагрузка, карантин, ошибки ----------
#
# access_token — секрет Fernet (cookies JSON для auth_kind='cookies' или
# access_token VK для auth_kind='token'). Время — naive UTC datetime: SQLite
# и PostgreSQL сравнивают одинаково, без строковых сюрпризов.

VK_TOKEN_COOLDOWN_SECONDS = 30 * 60
VK_TOKEN_MAX_ERROR_LEN = 500
# Метка «аккаунт разлогинился»: error_code 5/7 от VK API. Держится в
# last_error, чтобы админка показала статус, а add_vk_tokens/reset сняли его.
VK_REAUTH_MARKER = "[reauth]"
VK_REAUTH_CODES = (5, 7)


def _vk_utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _vk_encrypt(value: str) -> str:
    return DataEncryptor(DB_ENCRYPTION_KEY).encrypt(value) or value


def _vk_decrypt(value: str | None) -> str:
    return DataEncryptor(DB_ENCRYPTION_KEY).decrypt(value) or ""


def _vk_row(row) -> dict:
    item = dict(row)
    item["access_token"] = _vk_decrypt(item.get("access_token"))
    item["is_active"] = bool(item.get("is_active", 0))
    item["needs_refresh"] = str(item.get("last_error") or "").startswith(VK_REAUTH_MARKER)
    return item


async def add_vk_tokens(items: list[dict], default_max_users: int | None = None) -> list[dict]:
    """Массово добавить/обновить VK-аккаунты пула по label.

    Повторная загрузка того же label обновляет секрет и снимает карантин
    (удобно после перевыпуска cookies). Лимит слотов при обновлении только
    растёт: обновление cookies не должно срезать уже выданную ёмкость.
    Пустые label/секрет отбрасываются.
    """
    default_max_users = int(default_max_users or VK_TOKEN_MAX_USERS)
    saved: list[dict] = []
    now = _vk_utcnow()
    async with conn() as db:
        for raw in items:
            label = str(raw.get("label") or "").strip()
            secret = str(raw.get("access_token") or raw.get("secret") or "").strip()
            if not label or not secret:
                continue
            try:
                max_users = int(raw.get("max_users") or default_max_users)
            except (TypeError, ValueError):
                max_users = default_max_users
            max_users = max(1, min(max_users, 10_000))
            auth_kind = str(raw.get("auth_kind") or "cookies").strip().lower()
            if auth_kind not in ("cookies", "token"):
                auth_kind = "cookies"
            await db.execute(
                "INSERT INTO vk_tokens "
                "(label, access_token, auth_kind, assigned_users, max_users, error_count, "
                " cooldown_until, is_active, created_at) "
                "VALUES (?, ?, ?, 0, ?, 0, NULL, 1, ?) "
                "ON CONFLICT(label) DO UPDATE SET "
                " access_token = excluded.access_token, auth_kind = excluded.auth_kind, "
                " max_users = MAX(vk_tokens.max_users, excluded.max_users), "
                " is_active = 1, cooldown_until = NULL, "
                " error_count = 0, last_error = NULL",
                (label, _vk_encrypt(secret), auth_kind, max_users, now),
            )
            row = await (await db.execute(
                "SELECT * FROM vk_tokens WHERE label = ?", (label,)
            )).fetchone()
            if row:
                saved.append(_vk_row(row))
    return saved


async def list_vk_tokens(active_only: bool = False) -> list[dict]:
    async with conn() as db:
        query = "SELECT * FROM vk_tokens"
        if active_only:
            query += " WHERE is_active = 1"
        query += " ORDER BY id"
        rows = await (await db.execute(query)).fetchall()
        return [_vk_row(row) for row in rows]


async def get_vk_token(token_id: int) -> dict | None:
    async with conn() as db:
        row = await (await db.execute(
            "SELECT * FROM vk_tokens WHERE id = ?", (int(token_id),)
        )).fetchone()
        return _vk_row(row) if row else None


async def acquire_vk_token(exclude_ids: tuple[int, ...] = ()) -> dict | None:
    """Занять слот у наименее загруженного токена (атомарно).

    Кандидаты: active, карантин истёк, assigned_users < max_users. Сортировка
    по доле загрузки, затем по абсолютной нагрузке и id. Инкремент условный:
    параллельные воркеры не превысят max_users.
    """
    now = _vk_utcnow()
    excluded = tuple(int(x) for x in exclude_ids if x is not None)
    for _ in range(3):
        placeholders = ""
        params: list = [now]
        if excluded:
            placeholders = " AND id NOT IN (" + ",".join("?" for _ in excluded) + ")"
            params.extend(excluded)
        async with conn() as db:
            row = await (await db.execute(
                "SELECT * FROM vk_tokens "
                "WHERE is_active = 1 AND (cooldown_until IS NULL OR cooldown_until <= ?) "
                "AND assigned_users < max_users" + placeholders +
                " ORDER BY (CAST(assigned_users AS REAL) / max_users) ASC, "
                "assigned_users ASC, id ASC LIMIT 1",
                tuple(params),
            )).fetchone()
            if not row:
                return None
            token_id = int(row["id"])
            cursor = await db.execute(
                "UPDATE vk_tokens SET assigned_users = assigned_users + 1, last_used_at = ? "
                "WHERE id = ? AND assigned_users < max_users",
                (now, token_id),
            )
            if int(getattr(cursor, "rowcount", 0) or 0) == 1:
                fresh = await (await db.execute(
                    "SELECT * FROM vk_tokens WHERE id = ?", (token_id,)
                )).fetchone()
                return _vk_row(fresh) if fresh else None
        # Гонка: слот заняли между SELECT и UPDATE — пробуем следующего.
    return None


async def release_vk_token(token_id: int) -> None:
    async with conn() as db:
        await db.execute(
            "UPDATE vk_tokens SET assigned_users = "
            "CASE WHEN assigned_users > 0 THEN assigned_users - 1 ELSE 0 END "
            "WHERE id = ?",
            (int(token_id),),
        )


async def quarantine_vk_token(
    token_id: int,
    message: str = "",
    cooldown_seconds: int = VK_TOKEN_COOLDOWN_SECONDS,
) -> None:
    """Увеличить error_count и поставить токен на паузу (по умолчанию 30 мин)."""
    until = _vk_utcnow() + timedelta(seconds=max(60, int(cooldown_seconds)))
    async with conn() as db:
        await db.execute(
            "UPDATE vk_tokens SET error_count = error_count + 1, cooldown_until = ?, "
            "last_error = ? WHERE id = ?",
            (until, str(message)[:VK_TOKEN_MAX_ERROR_LEN], int(token_id)),
        )


async def mark_vk_token_reauth(token_id: int, error_code: int, message: str = "") -> None:
    """Сессия VK истекла: до замены токена аккаунт не выдаётся клиентам.

    ``error_code`` 5/7 означает, что cookies/токен больше не авторизуют
    запросы. Выводим аккаунт из пула и оставляем метку, по которой админка
    показывает «нужно обновить». add_vk_tokens/reset_vk_token возвращают
    запись в строй после перевыпуска секрета.
    """
    note = f"{VK_REAUTH_MARKER} error_code: {int(error_code)}"
    if message:
        note += f": {str(message)[:VK_TOKEN_MAX_ERROR_LEN]}"
    now = _vk_utcnow()
    async with conn() as db:
        await db.execute(
            "UPDATE vk_tokens SET is_active = 0, cooldown_until = ?, "
            "error_count = error_count + 1, last_error = ? WHERE id = ?",
            (now, note[:VK_TOKEN_MAX_ERROR_LEN], int(token_id)),
        )


async def reset_vk_token(token_id: int) -> None:
    """Снять карантин, обнулить ошибки и вернуть токен в пул."""
    async with conn() as db:
        await db.execute(
            "UPDATE vk_tokens SET cooldown_until = NULL, error_count = 0, "
            "last_error = NULL, is_active = 1 WHERE id = ?",
            (int(token_id),),
        )


async def deactivate_vk_token(token_id: int) -> None:
    """Убрать токен из выдачи, сохранив историю выданных хешей."""
    async with conn() as db:
        await db.execute(
            "UPDATE vk_tokens SET is_active = 0, cooldown_until = NULL WHERE id = ?",
            (int(token_id),),
        )


async def vk_token_capacity() -> dict:
    """Сводка пула: всего/активных/доступных слотов и суммарная ёмкость."""
    now = _vk_utcnow()
    async with conn() as db:
        row = await (await db.execute(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN is_active = 1 THEN 1 ELSE 0 END), 0) AS active, "
            "COALESCE(SUM(CASE WHEN is_active = 1 "
            "  AND (cooldown_until IS NULL OR cooldown_until <= ?) THEN 1 ELSE 0 END), 0) AS ready, "
            "COALESCE(SUM(CASE WHEN is_active = 1 THEN assigned_users ELSE 0 END), 0) AS assigned, "
            "COALESCE(SUM(CASE WHEN is_active = 1 THEN max_users ELSE 0 END), 0) AS capacity "
            "FROM vk_tokens",
            (now,),
        )).fetchone()
    return {
        "total": int(row["total"] or 0),
        "active": int(row["active"] or 0),
        "ready": int(row["ready"] or 0),
        "assigned": int(row["assigned"] or 0),
        "capacity": int(row["capacity"] or 0),
    }


# ---------- коды привязки сайта ----------

async def get_bind_code(code: str) -> dict | None:
    """Запись bind_codes по коду (для deep-link t.me/<bot>?start=bind_<code>)."""
    async with conn() as db:
        row = await (await db.execute(
            "SELECT * FROM bind_codes WHERE code = ? AND used = 0", (code,)
        )).fetchone()
        return dict(row) if row else None


async def mark_bind_code_used(code: str) -> None:
    async with conn() as db:
        await db.execute("UPDATE bind_codes SET used = 1 WHERE code = ?", (code,))


async def get_site_user_by_id(site_user_id: int) -> dict | None:
    async with conn() as db:
        row = await (await db.execute("SELECT * FROM site_users WHERE id = ?", (site_user_id,))).fetchone()
        return dict(row) if row else None


# ---------- вход на сайт через Telegram ----------

async def create_login_request(code: str) -> None:
    """Создаёт запрос на вход (код подтверждает бот)."""
    async with conn() as db:
        await db.execute(
            "INSERT OR REPLACE INTO login_requests (code, telegram_id, created_at, used) "
            "VALUES (?, NULL, ?, 0)",
            (code, int(time.time())),
        )


async def create_auto_login(code: str, telegram_id: int, username: str | None = None) -> None:
    """Одноразовая ссылка автовхода на сайт, созданная ботом.

    telegram_id известен сразу (ссылка генерируется внутри Telegram),
    поэтому сайт по такому коду входит без подтверждения в боте.
    """
    async with conn() as db:
        await db.execute(
            "INSERT OR REPLACE INTO login_requests (code, telegram_id, username, created_at, used) "
            "VALUES (?, ?, ?, ?, 0)",
            (code, telegram_id, username, int(time.time())),
        )


async def confirm_login_request(code: str, telegram_id: int, username: str | None = None) -> bool:
    """Бот подтверждает вход: записывает telegram_id (только один раз)."""
    async with conn() as db:
        cur = await db.execute(
            "UPDATE login_requests SET telegram_id = ?, username = COALESCE(?, username) "
            "WHERE code = ? AND telegram_id IS NULL AND used = 0",
            (telegram_id, username, code),
        )
        return cur.rowcount > 0


async def get_login_request(code: str) -> dict | None:
    async with conn() as db:
        row = await (await db.execute(
            "SELECT * FROM login_requests WHERE code = ?", (code,)
        )).fetchone()
        return dict(row) if row else None


async def mark_login_request_used(code: str) -> None:
    async with conn() as db:
        await db.execute("UPDATE login_requests SET used = 1 WHERE code = ?", (code,))


async def cleanup_login_requests(max_age: int = 3600) -> int:
    """Удаляет старые и использованные запросы на вход.

    Сканеры/боты могут дёргать /login/telegram тысячи раз — без очистки
    таблица login_requests растёт бесконечно.
    """
    cutoff = int(time.time()) - int(max_age)
    async with conn() as db:
        cur = await db.execute(
            "DELETE FROM login_requests WHERE created_at < ? OR used = 1", (cutoff,)
        )
        return cur.rowcount or 0


# ---------- plans ----------

async def list_plans() -> list[dict]:
    async with conn() as db:
        cur = await db.execute("SELECT * FROM plans ORDER BY sort_order ASC, id ASC")
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def get_plan(plan_id: str) -> dict | None:
    async with conn() as db:
        cur = await db.execute("SELECT * FROM plans WHERE id = ?", (plan_id,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def upsert_plan(plan_id: str, name: str, days: int, price: float,
                      traffic_gb: int, max_devices: int) -> None:
    async with conn() as db:
        cur = await db.execute("SELECT sort_order FROM plans WHERE id = ?", (plan_id,))
        row = await cur.fetchone()
        if row is not None:
            sort_order = row["sort_order"]
        else:
            m = await (await db.execute("SELECT COALESCE(MAX(sort_order), 0) m FROM plans")).fetchone()
            sort_order = int(m["m"]) + 1
        await db.execute(
            "INSERT INTO plans (id, name, days, price, traffic_gb, max_devices, sort_order, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name, days=excluded.days, price=excluded.price, "
            "traffic_gb=excluded.traffic_gb, max_devices=excluded.max_devices",
            (plan_id, name, days, price, traffic_gb, max_devices, sort_order, int(time.time())),
        )


async def delete_plan(plan_id: str) -> None:
    async with conn() as db:
        await db.execute("DELETE FROM plans WHERE id = ?", (plan_id,))


# ---------- stats ----------

async def stats() -> dict:
    now = int(time.time())
    async with conn() as db:
        customers = (await (await db.execute("SELECT COUNT(*) c FROM customers")).fetchone())["c"]
        active = (await (await db.execute(
            "SELECT COUNT(*) c FROM customers WHERE wdtt_password IS NOT NULL AND expires_at > ?",
            (now,),
        )).fetchone())["c"]
        paid = (await (await db.execute(
            "SELECT COUNT(*) c FROM payments WHERE status IN ('paid', 'fulfilled')"
        )).fetchone())["c"]
        revenue = (await (await db.execute(
            "SELECT SUM(CAST(amount AS REAL)) s FROM payments WHERE status IN ('paid', 'fulfilled')"
        )).fetchone())["s"]
    return {
        "customers": customers,
        "active": active,
        "paid": paid,
        "revenue": float(revenue or 0.0),
    }


# ---------- администраторы (динамические: по TG ID или ссылкой-приглашением) ----------

_ADMIN_CACHE: set[int] | None = None


async def _refresh_admin_cache() -> None:
    global _ADMIN_CACHE
    async with conn() as db:
        cur = await db.execute("SELECT telegram_id FROM admins")
        _ADMIN_CACHE = {int(r["telegram_id"]) for r in await cur.fetchall()}


def admin_ids_all() -> set[int]:
    """Все ID админов: из конфига ADMIN_IDS + назначенные через панель (кеш БД)."""
    from config import ADMIN_IDS
    ids = set(ADMIN_IDS)
    if _ADMIN_CACHE:
        ids |= _ADMIN_CACHE
    return ids


def is_admin_cached(telegram_id: int) -> bool:
    """Синхронная проверка: админ = в конфиге ADMIN_IDS или назначен через панель."""
    return int(telegram_id) in admin_ids_all()


async def list_admins() -> list[dict]:
    async with conn() as db:
        cur = await db.execute("SELECT * FROM admins ORDER BY created_at")
        return [dict(r) for r in await cur.fetchall()]


async def add_admin(telegram_id: int, added_by: int | None = None, source: str = "manual") -> bool:
    """Назначает админа. True — добавлен, False — уже был."""
    async with conn() as db:
        cur = await db.execute(
            "INSERT OR IGNORE INTO admins(telegram_id, added_by, source, created_at) VALUES (?,?,?,?)",
            (int(telegram_id), added_by, source, int(time.time())),
        )
        await db.commit()
        added = cur.rowcount > 0
    await _refresh_admin_cache()
    return added


async def remove_admin(telegram_id: int) -> bool:
    """Снимает админа, назначенного через панель. True — удалён."""
    async with conn() as db:
        cur = await db.execute("DELETE FROM admins WHERE telegram_id = ?", (int(telegram_id),))
        await db.commit()
        removed = cur.rowcount > 0
    await _refresh_admin_cache()
    return removed


async def create_admin_invite(created_by: int | None = None) -> dict:
    """Создаёт одноразовую ссылку-приглашение в админы: t.me/<bot>?start=admin_<code>."""
    code = secrets.token_urlsafe(16)
    async with conn() as db:
        await db.execute(
            "INSERT INTO admin_invites(code, created_by, created_at, used, used_by) VALUES (?,?,?,0,NULL)",
            (code, created_by, int(time.time())),
        )
        await db.commit()
        cur = await db.execute("SELECT * FROM admin_invites WHERE code = ?", (code,))
        row = await cur.fetchone()
        return dict(row) if row else {}


async def list_admin_invites() -> list[dict]:
    async with conn() as db:
        cur = await db.execute("SELECT * FROM admin_invites ORDER BY created_at DESC")
        return [dict(r) for r in await cur.fetchall()]


async def revoke_admin_invite(code: str) -> bool:
    """Отзывает неиспользованное приглашение. True — отозвано."""
    async with conn() as db:
        cur = await db.execute("DELETE FROM admin_invites WHERE code = ? AND used = 0", (code,))
        await db.commit()
        return cur.rowcount > 0


async def consume_admin_invite(code: str, telegram_id: int) -> str:
    """Принимает приглашение: 'ok' — пользователь стал админом, 'used' — ссылка занята, 'not_found'."""
    async with conn() as db:
        cur = await db.execute("SELECT * FROM admin_invites WHERE code = ?", (code,))
        row = await cur.fetchone()
        if not row:
            return "not_found"
        if row["used"]:
            return "used"
        await db.execute(
            "UPDATE admin_invites SET used = 1, used_by = ? WHERE code = ?",
            (int(telegram_id), code),
        )
        await db.execute(
            "INSERT OR IGNORE INTO admins(telegram_id, added_by, source, created_at) VALUES (?,?,?,?)",
            (int(telegram_id), row["created_by"], "invite", int(time.time())),
        )
        await db.commit()
    await _refresh_admin_cache()
    return "ok"


# ---------- настройки экосистемы (редактируются из админ-панели) ----------

DEFAULT_APP_WINDOWS_URL = (
    "https://github.com/ildarmaga/wdtt/releases/download/v1.5.76/pwdtt-client-windows-amd64.exe"
)


async def get_setting(key: str, default: str | None = None) -> str | None:
    async with conn() as db:
        cur = await db.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = await cur.fetchone()
        return row["value"] if row else default


async def set_setting(key: str, value: str) -> None:
    async with conn() as db:
        await db.execute(
            "INSERT INTO settings(key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, value, int(time.time())),
        )
        await db.commit()


async def get_app_windows_url() -> str:
    """Эффективная ссылка на PWDTT (Windows): из админ-панели (БД) или из конфига по умолчанию."""
    import config
    val = (await get_setting("app_windows_url")) or ""
    return val.strip() or config.APP_WINDOWS_URL or DEFAULT_APP_WINDOWS_URL


async def get_openflux_url() -> str:
    """Эффективный URL документа OpenFlux: из админ-панели (БД) или из конфига по умолчанию."""
    import config
    val = (await get_setting("openflux_url")) or ""
    return val.strip() or config.OPENFLUX_URL or ""


async def get_openflux_secret() -> str:
    """Эффективный секрет шифрования OpenFlux: из админ-панели (БД) или из конфига."""
    import config
    val = (await get_setting("openflux_secret")) or ""
    return val.strip() or config.OPENFLUX_SECRET or ""


# ==============================================================================
# VK Hash Lazy Initialization Helpers
# ==============================================================================

async def is_vk_hash_initialized(telegram_id: int) -> bool:
    """Проверить, инициализирован ли VK hash для пользователя."""
    async with conn() as db:
        cur = await db.execute(
            "SELECT vk_hash_initialized FROM customers WHERE telegram_id = ?",
            (telegram_id,)
        )
        row = await cur.fetchone()
        return bool(row and row["vk_hash_initialized"])


async def mark_vk_hash_initialized(telegram_id: int, vk_hash: str) -> None:
    """Пометить VK hash как инициализированный и сохранить сам hash."""
    import time
    async with conn() as db:
        await db.execute(
            "UPDATE customers SET vk_hash_initialized = 1, vk_hash_created_at = ? WHERE telegram_id = ?",
            (int(time.time()), telegram_id)
        )
        await db.commit()


async def get_customer_vk_hash(telegram_id: int) -> str | None:
    """Получить текущий VK hash пользователя из панели (через wdtt_password)."""
    async with conn() as db:
        cur = await db.execute(
            "SELECT wdtt_password FROM customers WHERE telegram_id = ?",
            (telegram_id,)
        )
        row = await cur.fetchone()
        if not row or not row["wdtt_password"]:
            return None

        # Need to fetch from panel using wdtt_password
        # This will be called from the plugin/panel integration
        return row["wdtt_password"]


async def get_customer_by_wdtt_password(wdtt_password: str) -> dict | None:
    """Найти пользователя по wdtt_password (для plugin integration)."""
    async with conn() as db:
        cur = await db.execute(
            "SELECT telegram_id, wdtt_password, expires_at, plan_id, server_id, sub_id, vk_hash_initialized, vk_hash_created_at "
            "FROM customers WHERE wdtt_password = ?",
            (wdtt_password,)
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def update_customer_vk_hash(telegram_id: int, vk_hash: str) -> None:
    """Обновить VK hash пользователя в панели через WDTT API.

    This should be called after creating a VK call via panel API.
    The panel client (wdtt.py) handles the actual API call.
    """
    # This is a placeholder - actual panel update happens via wdtt.py client
    # We just mark it as initialized here
    await mark_vk_hash_initialized(telegram_id, vk_hash)


async def get_uninitialized_vk_customers() -> list[dict]:
    """Получить список пользователей с активной подпиской, у которых не инициализирован VK hash."""
    import time
    now = int(time.time())
    async with conn() as db:
        cur = await db.execute(
            """SELECT telegram_id, wdtt_password, expires_at, server_id
               FROM customers
               WHERE vk_hash_initialized = 0
               AND expires_at > ?
               AND wdtt_password IS NOT NULL
               AND wdtt_password != ''""",
            (now,)
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


# ---------- режимы подписки и промокоды (Этап 2) ----------

_CUSTOMER_UPDATABLE = {
    "expires_at",
    "plan_id",
    "server_id",
    "sub_token",
    "email",
    "wdtt_password",
    "vless_profile",
    "openflux_profile",
    "is_vip",
    "is_paused",
    "paused_at",
    "last_promise_at",
    "custom_direct_domains",
    "low_data_mode",
    "expert_mode",
    "agreed_to_terms_at",
    "aivpn_uri",
    "utm_source",
    "ref_percent",
    "yookassa_payment_method_id",
    "payment_method_id",
}


async def update_customer_fields(telegram_id: int, **fields) -> None:
    """Обновить разрешённые поля customers (bool -> 0/1, list/dict -> JSON)."""
    import json as _json

    updates: list[str] = []
    params: list = []
    for key, value in fields.items():
        if key not in _CUSTOMER_UPDATABLE:
            continue
        if isinstance(value, bool):
            value = 1 if value else 0
        elif isinstance(value, (list, dict)):
            value = _json.dumps(value, ensure_ascii=False)
        updates.append(f"{key} = ?")
        params.append(value)
    if not updates:
        return
    params.append(telegram_id)
    async with conn() as db:
        await db.execute(
            f"UPDATE customers SET {', '.join(updates)} WHERE telegram_id = ?", tuple(params)
        )


async def count_paid_payments(telegram_id: int) -> int:
    async with conn() as db:
        row = await (await db.execute(
            "SELECT COUNT(*) AS c FROM payments WHERE telegram_id = ? AND status = 'paid'",
            (telegram_id,),
        )).fetchone()
        return int(row["c"] or 0)


async def create_promocode(
    code: str,
    *,
    discount_percent: int = 0,
    bonus_days: int = 0,
    max_uses: int = 0,
    expires_at: int = 0,
) -> dict:
    import time as _time

    code = (code or "").strip().upper()
    if not code:
        raise ValueError("promocode is empty")
    async with conn() as db:
        await db.execute(
            "INSERT INTO promocodes (code, discount_percent, bonus_days, max_uses, used_count, expires_at, created_at) "
            "VALUES (?, ?, ?, ?, 0, ?, ?) "
            "ON CONFLICT(code) DO UPDATE SET discount_percent = excluded.discount_percent, "
            "bonus_days = excluded.bonus_days, max_uses = excluded.max_uses, expires_at = excluded.expires_at",
            (code, int(discount_percent), int(bonus_days), int(max_uses), int(expires_at), int(_time.time())),
        )
    return await get_promocode(code)


async def get_promocode(code: str) -> dict | None:
    code = (code or "").strip().upper()
    if not code:
        return None
    async with conn() as db:
        row = await (await db.execute(
            "SELECT * FROM promocodes WHERE code = ?", (code,)
        )).fetchone()
        return dict(row) if row else None


async def redeem_promocode(code: str, now: int | None = None) -> dict:
    """Проверить и учесть промокод. Возвращает {code, discount_percent, bonus_days}."""
    import time as _time

    now = int(now if now is not None else _time.time())
    promo = await get_promocode(code)
    if not promo:
        raise ValueError("Промокод не найден")
    if int(promo.get("expires_at") or 0) and int(promo["expires_at"]) < now:
        raise ValueError("Промокод истёк")
    max_uses = int(promo.get("max_uses") or 0)
    used = int(promo.get("used_count") or 0)
    if max_uses and used >= max_uses:
        raise ValueError("Промокод исчерпан")
    async with conn() as db:
        await db.execute(
            "UPDATE promocodes SET used_count = used_count + 1 WHERE code = ?", (promo["code"],)
        )
    return {
        "code": promo["code"],
        "discount_percent": int(promo.get("discount_percent") or 0),
        "bonus_days": int(promo.get("bonus_days") or 0),
    }


async def list_promocodes(limit: int = 100) -> list[dict]:
    async with conn() as db:
        rows = await (await db.execute(
            "SELECT * FROM promocodes ORDER BY created_at DESC LIMIT ?", (int(limit),)
        )).fetchall()
        return [dict(row) for row in rows]


# ---------- семейные ссылки (sub_tokens) и удаление аккаунта ----------

async def list_sub_tokens(user_id: int) -> list[dict]:
    async with conn() as db:
        rows = await (await db.execute(
            "SELECT id, user_id, token, label, created_at FROM sub_tokens "
            "WHERE user_id = ? ORDER BY created_at",
            (int(user_id),),
        )).fetchall()
        return [dict(row) for row in rows]


async def create_sub_token(user_id: int, label: str = "", max_links: int = 10) -> dict:
    existing = await list_sub_tokens(user_id)
    if len(existing) >= int(max_links):
        raise ValueError(f"Максимум семейных ссылок: {max_links}")
    token = secrets.token_urlsafe(24)
    now = int(time.time())
    async with conn() as db:
        await db.execute(
            "INSERT INTO sub_tokens (user_id, token, label, created_at) VALUES (?, ?, ?, ?)",
            (int(user_id), token, (label or "").strip()[:64], now),
        )
        row = await (await db.execute(
            "SELECT id, user_id, token, label, created_at FROM sub_tokens WHERE token = ?",
            (token,),
        )).fetchone()
    return dict(row)


async def delete_sub_token(user_id: int, token_id: int) -> bool:
    async with conn() as db:
        cursor = await db.execute(
            "DELETE FROM sub_tokens WHERE id = ? AND user_id = ?",
            (int(token_id), int(user_id)),
        )
        return bool(getattr(cursor, "rowcount", 1))


async def save_push_subscription(user_id: int, endpoint: str, p256dh: str, auth: str) -> dict:
    now = int(time.time())
    async with conn() as db:
        await db.execute(
            "INSERT INTO push_subscriptions (user_id, endpoint, p256dh, auth, created_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(endpoint) DO UPDATE SET user_id = excluded.user_id, "
            "p256dh = excluded.p256dh, auth = excluded.auth",
            (int(user_id), endpoint, p256dh, auth, now),
        )
        row = await (await db.execute(
            "SELECT id, user_id, endpoint, p256dh, auth, created_at "
            "FROM push_subscriptions WHERE endpoint = ?",
            (endpoint,),
        )).fetchone()
    if row is None:
        raise RuntimeError("push subscription not saved")
    return dict(row)


async def list_push_subscriptions() -> list[dict]:
    async with conn() as db:
        rows = await (await db.execute(
            "SELECT p.id, p.user_id, p.endpoint, p.p256dh, p.auth, p.created_at, "
            "c.sub_token, c.sub_id "
            "FROM push_subscriptions p LEFT JOIN customers c ON c.telegram_id = p.user_id "
            "ORDER BY p.created_at"
        )).fetchall()
        return [dict(row) for row in rows]


async def count_push_subscriptions() -> int:
    async with conn() as db:
        row = await (await db.execute("SELECT COUNT(*) AS c FROM push_subscriptions")).fetchone()
    return int(row["c"] or 0) if row is not None else 0


async def delete_push_subscription(endpoint: str) -> None:
    async with conn() as db:
        await db.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))


async def delete_customer(telegram_id: int) -> None:
    """Удалить аккаунт: профиль, семейные ссылки, триал, identities.

    Платежи сохраняем — они нужны для бухгалтерии и возвратов.
    """
    async with conn() as db:
        await db.execute("DELETE FROM push_subscriptions WHERE user_id = ?", (int(telegram_id),))
        await db.execute("DELETE FROM sub_tokens WHERE user_id = ?", (int(telegram_id),))
        await db.execute("DELETE FROM trials WHERE telegram_id = ?", (int(telegram_id),))
        await db.execute("DELETE FROM identities WHERE user_id = ?", (int(telegram_id),))
        await db.execute("DELETE FROM customers WHERE telegram_id = ?", (int(telegram_id),))
