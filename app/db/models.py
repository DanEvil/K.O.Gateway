"""Database record shapes and SQLAlchemy models."""

from typing import NotRequired, TypedDict

from sqlalchemy import Boolean, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from app.core.security import DataEncryptor
from config import DB_ENCRYPTION_KEY


class Base(DeclarativeBase):
    pass


class EncryptedString(TypeDecorator[str]):
    """Encrypt string values when SQLAlchemy binds or reads a column."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect) -> str | None:
        return DataEncryptor(DB_ENCRYPTION_KEY).encrypt(value)

    def process_result_value(self, value: str | None, dialect) -> str | None:
        return DataEncryptor(DB_ENCRYPTION_KEY).decrypt(value)


class ServerModel(Base):
    __tablename__ = "servers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    base_url: Mapped[str] = mapped_column(String, nullable=False)
    username: Mapped[str] = mapped_column(String, nullable=False)
    password: Mapped[str] = mapped_column(EncryptedString(), nullable=False)
    verify_ssl: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[int] = mapped_column(Integer, nullable=False)
    ssh_host: Mapped[str | None] = mapped_column(String)
    ssh_port: Mapped[int | None] = mapped_column(Integer)
    ssh_user: Mapped[str | None] = mapped_column(String)
    ssh_password: Mapped[str | None] = mapped_column(EncryptedString())


class Customer(TypedDict):
    telegram_id: int
    username: NotRequired[str | None]
    wdtt_password: NotRequired[str | None]
    expires_at: int
    plan_id: NotRequired[str | None]
    server_id: NotRequired[int | None]
    sub_id: NotRequired[str | None]
    sub_token: NotRequired[str | None]
    vless_profile: NotRequired[str | None]
    openflux_profile: NotRequired[str | None]


class Payment(TypedDict):
    id: int
    telegram_id: int
    payment_id: str
    plan_id: str
    amount: str
    status: str
    created_at: int
    paid_at: NotRequired[int | None]
