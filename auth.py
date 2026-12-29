from typing import NamedTuple

from fastapi import Depends, HTTPException, Security
from fastapi.security import APIKeyHeader

from database import settings


class Principal(NamedTuple):
    tenant: str
    actor: str
    role: str


def identify(key: str = Security(APIKeyHeader(name="X-API-Key", auto_error=False))):
    identity = settings.ledger_keys.get(key)
    if not identity or identity[2] not in {"read", "write"}:
        raise HTTPException(401, "Invalid API key")
    return Principal(*identity)


def writer(user: Principal = Depends(identify)):
    if user.role != "write":
        raise HTTPException(403, "Advisor access required")
    return user
