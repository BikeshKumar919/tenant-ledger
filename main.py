from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from auth import Principal, writer
from database import engine, entries, metadata


@asynccontextmanager
async def lifespan(app):
    metadata.create_all(engine)
    yield


app = FastAPI(title="Tenant Ledger", lifespan=lifespan)
c = entries.c
Advisor = Annotated[Principal, Depends(writer)]
Reference = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")]


def today():
    return datetime.now(timezone.utc).date()


class RequestId(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    external_id: str = Field(min_length=1, max_length=100)


class Movement(RequestId):
    client_ref: Reference
    destination: Reference | None = None
    kind: Literal["deposit", "withdrawal", "fee", "transfer"]
    currency: Literal["USD", "EUR", "GBP", "INR"]
    amount: Decimal = Field(gt=0, max_digits=18, decimal_places=2)
    effective_date: date

    @field_validator("amount", mode="before")
    @classmethod
    def exact_input(cls, value):
        if type(value) not in (int, str):
            raise ValueError("Use a decimal string or whole number")
        return value

    @field_validator("effective_date", mode="before")
    @classmethod
    def iso_date(cls, value):
        if not isinstance(value, str) or len(value) != 10 or value[4] != "-" or value[7] != "-":
            raise ValueError("Use YYYY-MM-DD")
        return value

    @model_validator(mode="after")
    def check_movement(self):
        if self.effective_date > today():
            raise ValueError("Future date")
        if (self.kind == "transfer") != (self.destination is not None):
            raise ValueError("Only transfers require a destination")
        if self.destination == self.client_ref:
            raise ValueError("Self transfer")
        return self


def record(db, user, data):
    # PostgreSQL arbitrates concurrent retries, including duplicate reversals.
    stmt = insert(entries).values(tenant=user.tenant, actor=user.actor, **data)
    new_id = db.scalar(stmt.on_conflict_do_nothing().returning(c.id))
    if new_id is not None:
        return {"status": "created", "id": new_id}
    existing = db.execute(select(entries).where(
        c.tenant == user.tenant, c.external_id == data["external_id"]
    )).mappings().first()
    if existing and existing["reversal_of"] == data.get("reversal_of") and all(
        existing[key] == value for key, value in data.items()
    ):
        return {"status": "duplicate", "id": existing["id"]}
    raise HTTPException(409, "Conflicting external ID or already reversed")


@app.get("/health")
def health():
    with engine.connect() as db:
        db.execute(select(1))
    return {"status": "ok"}


@app.post("/transactions")
def post(row: Movement, user: Advisor):
    with engine.begin() as db:
        return record(db, user, row.model_dump())


@app.post("/transactions/bulk")
def bulk(rows: Annotated[list[Any], Field(min_length=1, max_length=500)], user: Advisor):
    results = []
    for index, raw in enumerate(rows):
        try:
            row = Movement.model_validate(raw)
            # Independent commits keep successful rows durable and avoid batch lock cycles.
            with engine.begin() as db:
                outcome = record(db, user, row.model_dump())
        except ValidationError as exc:
            outcome = {"status": "invalid", "errors": exc.errors(
                include_input=False, include_context=False, include_url=False
            )}
        except HTTPException as exc:
            outcome = {"status": "conflict", "reason": exc.detail}
        results.append({"index": index, **outcome})
    return results
