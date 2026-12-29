from sqlalchemy import (
    BigInteger, CheckConstraint, Column, Date, DateTime, ForeignKeyConstraint,
    Index, MetaData, Numeric, String, Table, UniqueConstraint, create_engine, func,
)
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str = "postgresql+psycopg://postgres:local_demo@127.0.0.1:55439/ledger"
    # Local fixtures only. Override the complete map via LEDGER_KEYS.
    ledger_keys: dict[str, tuple[str, str, str]] = {
        "demo-a": ("northbridge", "advisor-a", "write"),
        "demo-b": ("other", "advisor-b", "write"),
        "demo-support": ("northbridge", "support", "read"),
    }


settings = Settings()
engine = create_engine(settings.database_url, pool_pre_ping=True)
metadata = MetaData()
entries = Table(
    "entries", metadata,
    Column("id", BigInteger, primary_key=True),
    Column("tenant", String, nullable=False),
    Column("external_id", String(100), nullable=False),
    Column("client_ref", String(80), nullable=False),
    Column("destination", String(80)),
    Column("kind", String, nullable=False),
    Column("amount", Numeric(18, 2), nullable=False),
    Column("currency", String, nullable=False),
    Column("effective_date", Date, nullable=False),
    Column("actor", String, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("reversal_of", BigInteger),
    UniqueConstraint("tenant", "external_id"),
    UniqueConstraint("tenant", "id"),
    UniqueConstraint("tenant", "reversal_of"),
    ForeignKeyConstraint(["tenant", "reversal_of"], ["entries.tenant", "entries.id"]),
    CheckConstraint("amount > 0 AND amount <> 'NaN'"),
    CheckConstraint("kind IN ('deposit','withdrawal','fee','transfer')"),
    CheckConstraint("currency IN ('USD','EUR','GBP','INR')"),
    CheckConstraint("(kind = 'transfer') = (destination IS NOT NULL)"),
    CheckConstraint("destination <> client_ref"),
    Index("client_history", "tenant", "client_ref", "effective_date"),
    Index("incoming_history", "tenant", "destination", "effective_date"),
)
