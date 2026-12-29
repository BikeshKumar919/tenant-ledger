from calendar import monthrange
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import Body, Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, ValidationError, WithJsonSchema, field_validator, model_validator
from sqlalchemy import case, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from auth import Principal, identify, writer
from database import engine, entries, metadata


@asynccontextmanager
async def lifespan(app):
    metadata.create_all(engine)
    yield


app = FastAPI(
    title="Tenant Ledger", lifespan=lifespan,
    description="Authorize with demo-a or demo-b for separate firms. "
                "demo-support can only read balances in firm A. "
                "To transfer, set kind to transfer and destination to another client reference.",
)
c = entries.c
Advisor = Annotated[Principal, Depends(writer)]
Reference = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")]


def today():
    return datetime.now(timezone.utc).date()


class RequestId(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    external_id: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$")


class Movement(RequestId):
    client_ref: Reference
    destination: Reference | None = None
    kind: Literal["deposit", "withdrawal", "fee", "transfer"]
    currency: Literal["USD", "EUR", "GBP", "INR"]
    amount: Annotated[Decimal, WithJsonSchema({
        "type": "string", "examples": ["123.45"],
        "description": "Positive decimal string, at most 16 whole and 2 fractional digits."
    })] = Field(gt=0, max_digits=18, decimal_places=2)
    effective_date: date

    @field_validator("amount", mode="before")
    @classmethod
    def exact_input(cls, value):
        if not isinstance(value, str) or len(value) > 19:
            raise ValueError("Use a decimal string of at most 19 characters")
        whole, dot, fraction = value.partition(".")
        if not value.isascii() or not whole.isdigit() or (dot and not (
            fraction.isdigit() and len(fraction) <= 2
        )):
            raise ValueError("Use digits with up to two decimal places")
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
    if existing and matches(existing, data):
        return {"status": "duplicate", "id": existing["id"]}
    raise HTTPException(409, "Conflicting external ID or already reversed")


def matches(existing, data):
    # Only the target ID is supplied by the caller for a reversal.
    # The server assigns its date once, even if retried after midnight.
    if "reversal_of" in data:
        return existing["reversal_of"] == data["reversal_of"]
    return existing["reversal_of"] is None and all(
        existing[key] == value for key, value in data.items()
    )


@app.get("/health")
def health():
    with engine.connect() as db:
        db.execute(select(1))
    return {"status": "ok"}


@app.post("/transactions")
def post(row: Movement, user: Advisor):
    with engine.begin() as db:
        return record(db, user, row.model_dump())


EXAMPLE = dict(external_id="custodian-1", client_ref="C1", amount="20.10",
               currency="USD", effective_date="2024-01-31", kind="deposit")


@app.post("/transactions/bulk")
def bulk(rows: Annotated[list[Any], Body(
    min_length=1, max_length=500, examples=[[EXAMPLE, dict(EXAMPLE, amount="-1"), EXAMPLE]]
)], user: Advisor):
    """Submit up to 500 transaction objects. Results use zero-based input indexes."""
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


@app.post("/transactions/{entry_id}/reverse")
def reverse(entry_id: Annotated[int, Field(gt=0, le=2**63 - 1)], request: RequestId, user: Advisor):
    with engine.begin() as db:
        original = db.execute(select(entries).where(
            c.tenant == user.tenant, c.id == entry_id
        )).mappings().first()
        if not original:
            raise HTTPException(404, "Entry not found")
        if original["reversal_of"] is not None:
            raise HTTPException(409, "Cannot reverse a reversal")
        data = {key: original[key] for key in ("client_ref", "destination", "kind", "currency", "amount")}
        data.update(external_id=request.external_id, reversal_of=entry_id, effective_date=today())
        return record(db, user, data)


def account(user, ref):
    return (c.tenant == user.tenant, or_(c.client_ref == ref, c.destination == ref))


def totals(user, ref, start, end):
    # One transfer row contributes opposite signs to its two clients.
    signed = case((c.reversal_of.is_(None), c.amount), else_=-c.amount)
    incoming = or_(c.kind == "deposit", c.destination == ref)
    inflows = func.sum(case((incoming, signed), else_=0))
    fees = func.sum(case((c.kind == "fee", signed), else_=0))
    outgoing = (c.client_ref == ref) & c.kind.in_(["withdrawal", "transfer"])
    outflows = func.sum(case((outgoing, signed), else_=0))
    stmt = select(
        c.currency, inflows.label("inflows"), outflows.label("outflows"),
        fees.label("fees"), (inflows - fees - outflows).label("net_change")
    ).where(*account(user, ref), c.effective_date.between(start, end)).group_by(c.currency)
    with engine.connect() as db:
        return {row.currency: {k: format(v, ".2f") for k, v in row._mapping.items()
                               if k != "currency"} for row in db.execute(stmt)}


@app.get("/clients/{ref}/balance")
def balance(ref: Reference, user: Annotated[Principal, Depends(identify)], as_of: date | None = None):
    """Return balances by currency through the given date, inclusive. Empty accounts return {}."""
    amounts = totals(user, ref, date.min, as_of or today())
    return {currency: values["net_change"] for currency, values in amounts.items()}


@app.get("/clients/{ref}/summary")
def summary(ref: Reference, user: Advisor, year: Annotated[int, Query(ge=1, le=9999)],
            month: Annotated[int, Query(ge=1, le=12)]):
    """Fees are separate from outflows. Reversals reduce the original category in their own month."""
    return totals(user, ref, date(year, month, 1), date(year, month, monthrange(year, month)[1]))


@app.get("/clients/{ref}/transactions")
def history(ref: Reference, user: Advisor, limit: Annotated[int, Query(ge=1, le=200)] = 50,
            before_id: Annotated[int | None, Query(gt=0, le=2**63 - 1)] = None):
    stmt = select(entries).where(*account(user, ref)).order_by(c.id.desc()).limit(limit)
    if before_id is not None:
        stmt = stmt.where(c.id < before_id)
    with engine.connect() as db:
        return [dict(row, amount=str(row["amount"])) for row in db.execute(stmt).mappings()]
