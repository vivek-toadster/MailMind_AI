from datetime import datetime
from sqlalchemy import create_engine, String, Text, ForeignKey, UniqueConstraint, JSON, Index, inspect, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from .core.config import settings

url = settings.database_url or "sqlite:///./mailmind.db"
engine = create_engine(url, connect_args={"check_same_thread": False} if url.startswith("sqlite") else {}, pool_pre_ping=True)
SessionLocal = sessionmaker(engine, expire_on_commit=False)

class Base(DeclarativeBase): pass

class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password: Mapped[str] = mapped_column(String(200))
    ai_consent: Mapped[bool] = mapped_column(default=False)

class Account(Base):
    __tablename__ = "email_accounts"
    __table_args__ = (UniqueConstraint("user_id", "provider", "email"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    provider: Mapped[str] = mapped_column(String(10))
    email: Mapped[str] = mapped_column(String(320))
    token: Mapped[str] = mapped_column(Text)  # Fernet-encrypted OAuth tokens
    status: Mapped[str] = mapped_column(String(20), default="connected")
    error: Mapped[str] = mapped_column(Text, default="")
    progress: Mapped[int] = mapped_column(default=0)
    last_sync: Mapped[datetime | None]
    vector_indexing: Mapped[bool] = mapped_column(default=False)
    vector_indexed: Mapped[int] = mapped_column(default=0)
    vector_index_total: Mapped[int] = mapped_column(default=0)

class Email(Base):
    __tablename__ = "emails"
    __table_args__ = (UniqueConstraint("account_id", "provider_id"), Index("ix_user_date", "user_id", "date"))
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    account_id: Mapped[int] = mapped_column(ForeignKey("email_accounts.id"), index=True)
    provider_id: Mapped[str] = mapped_column(String(300))
    sender_name: Mapped[str] = mapped_column(String(300), default="")
    sender: Mapped[str] = mapped_column(String(320), default="", index=True)
    recipients: Mapped[str] = mapped_column(Text, default="")
    subject: Mapped[str] = mapped_column(Text, default="")
    snippet: Mapped[str] = mapped_column(Text, default="")
    body: Mapped[str] = mapped_column(Text, default="")
    date: Mapped[datetime]  # UTC
    is_read: Mapped[bool] = mapped_column(default=True)
    starred: Mapped[bool] = mapped_column(default=False)
    folder: Mapped[str] = mapped_column(String(10), default="inbox")  # inbox|sent|drafts|archived|trash|spam
    important: Mapped[bool] = mapped_column(default=False)
    category: Mapped[str] = mapped_column(String(20), default="general")
    provider_labels: Mapped[list[str] | None] = mapped_column(JSON, default=list)
    vector_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    classification_pending: Mapped[bool] = mapped_column(default=False)
    attachments: Mapped[list] = mapped_column(JSON, default=list)
    ai: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    lead_status: Mapped[str] = mapped_column(String(20), default="")  # ""|new|contacted|follow_up

def get_db():
    with SessionLocal() as db:
        yield db

def migrate_email_columns(target_engine=engine):
    inspector = inspect(target_engine)
    tables = set(inspector.get_table_names())
    email_additions = {
        "provider_labels": "JSON",
        "vector_hash": "VARCHAR(64)",
        "classification_pending": "BOOLEAN DEFAULT FALSE",
    }
    account_additions = {
        "vector_indexing": "BOOLEAN DEFAULT FALSE",
        "vector_indexed": "INTEGER DEFAULT 0",
        "vector_index_total": "INTEGER DEFAULT 0",
    }
    with target_engine.begin() as conn:
        for table, additions in (
            ("emails", email_additions),
            ("email_accounts", account_additions),
        ):
            if table not in tables:
                continue
            columns = {column["name"] for column in inspector.get_columns(table)}
            for name, sql_type in additions.items():
                if name not in columns:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"))
        if target_engine.dialect.name == "postgresql" and "emails" in tables:
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_emails_search_gin ON emails USING GIN "
                "(to_tsvector('simple', coalesce(sender, '') || ' ' || "
                "coalesce(sender_name, '') || ' ' || coalesce(subject, '') || ' ' || "
                "coalesce(body, '')))"
            ))
