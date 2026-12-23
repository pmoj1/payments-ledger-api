from pydantic import BaseModel, Field, field_validator
from .models import AccountType

class AccountCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    type: AccountType
    currency: str = "AUD"
    @field_validator("currency")
    @classmethod
    def aud_only(cls, v):
        if v != "AUD":
            raise ValueError("only AUD is supported in this portfolio project")
        return v

class AccountOut(BaseModel):
    id: int; name: str; type: AccountType; currency: str
    model_config = {"from_attributes": True}

class LineIn(BaseModel):
    account_id: int
    debit_cents: int = Field(default=0, ge=0)
    credit_cents: int = Field(default=0, ge=0)

class JournalEntryCreate(BaseModel):
    description: str = ""
    lines: list[LineIn] = Field(min_length=2)

class LineOut(BaseModel):
    account_id: int; debit_cents: int; credit_cents: int
    model_config = {"from_attributes": True}

class EntryOut(BaseModel):
    id: int; description: str; kind: str; reversal_of_id: int | None
    lines: list[LineOut]
    model_config = {"from_attributes": True}

class DepositCreate(BaseModel):
    account_id: int
    amount_cents: int = Field(gt=0)
    description: str = "Deposit"

class TransferCreate(BaseModel):
    from_account_id: int
    to_account_id: int
    amount_cents: int = Field(gt=0)
    description: str = "Transfer"

class BalanceOut(BaseModel):
    account_id: int; name: str; type: AccountType; currency: str
    balance_cents: int; total_debits_cents: int; total_credits_cents: int
