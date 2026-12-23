import enum
from datetime import datetime, timezone
from sqlalchemy import Boolean, Column, Date, Integer, String, DateTime, ForeignKey, Enum, UniqueConstraint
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
    # Value date = when the transaction economically happened (statement
    # date), which can differ from created_at (when it was posted here).
    # Analytics group by value_date so backdated/imported entries land
    # in the right month.
    value_date = Column(Date, nullable=True, index=True)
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

class ImportedTransaction(Base):
    """Fingerprint of a bank-CSV row already imported.

    The fingerprint (date + amount + description + running balance)
    makes re-importing the same export a no-op: the row is recognised
    and skipped instead of double-posting. Stored in the same commit
    as its journal entry, so the two can never drift apart.
    """
    __tablename__ = "imported_transactions"
    __table_args__ = (UniqueConstraint("fingerprint", name="uq_import_fingerprint"),)
    id = Column(Integer, primary_key=True)
    fingerprint = Column(String(64), nullable=False, index=True)
    source = Column(String(30), default="commbank-csv")
    entry_id = Column(Integer, ForeignKey("journal_entries.id"), nullable=False)
    imported_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("key", name="uq_idempotency_key"),)
    id = Column(Integer, primary_key=True)
    key = Column(String(200), nullable=False, index=True)
    request_hash = Column(String(64), nullable=False)
    entry_id = Column(Integer, ForeignKey("journal_entries.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

class Budget(Base):
    """Monthly spending limit for one expense category (account name)."""
    __tablename__ = "budgets"
    __table_args__ = (UniqueConstraint("category", "month",
                                       name="uq_budget_category_month"),)
    id = Column(Integer, primary_key=True)
    category = Column(String(120), nullable=False)
    month = Column(String(7), nullable=False, index=True)  # YYYY-MM
    limit_cents = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

class Goal(Base):
    """Savings goal. Progress = manual saved_cents + linked account
    balance (when account_id is set). is_example marks seeded demo
    data so it is never mistaken for a real commitment."""
    __tablename__ = "goals"
    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False)
    target_cents = Column(Integer, nullable=False)
    saved_cents = Column(Integer, default=0, nullable=False)
    account_id = Column(Integer, ForeignKey("accounts.id"), nullable=True)
    deadline = Column(Date, nullable=True)
    is_example = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
