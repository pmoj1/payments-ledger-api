import enum
from datetime import datetime, timezone
from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, Enum, UniqueConstraint
from sqlalchemy.orm import relationship
from .database import Base

class AccountType(str, enum.Enum):
    asset = "asset"; liability = "liability"; equity = "equity"
    revenue = "revenue"; expense = "expense"

# Normal balance side: debit-normal accounts increase with debits.
DEBIT_NORMAL = {AccountType.asset, AccountType.expense}

class Account(Base):
    __tablename__ = "accounts"
    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False)
    type = Column(Enum(AccountType), nullable=False)
    currency = Column(String(3), default="AUD", nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    lines = relationship("JournalLine", back_populates="account")

class JournalEntry(Base):
    """Immutable once posted. Corrections are reversal entries, never edits."""
    __tablename__ = "journal_entries"
    id = Column(Integer, primary_key=True)
    description = Column(String(255), default="")
    kind = Column(String(30), default="journal")  # journal|deposit|transfer|reversal
    reversal_of_id = Column(Integer, ForeignKey("journal_entries.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    lines = relationship("JournalLine", back_populates="entry", cascade="all, delete-orphan")

class JournalLine(Base):
    __tablename__ = "journal_lines"
    id = Column(Integer, primary_key=True)
    entry_id = Column(Integer, ForeignKey("journal_entries.id"), nullable=False)
    account_id = Column(Integer, ForeignKey("accounts.id"), nullable=False)
    debit_cents = Column(Integer, default=0, nullable=False)
    credit_cents = Column(Integer, default=0, nullable=False)
    entry = relationship("JournalEntry", back_populates="lines")
    account = relationship("Account", back_populates="lines")

class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("key", name="uq_idempotency_key"),)
    id = Column(Integer, primary_key=True)
    key = Column(String(200), nullable=False, index=True)
    request_hash = Column(String(64), nullable=False)
    entry_id = Column(Integer, ForeignKey("journal_entries.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
