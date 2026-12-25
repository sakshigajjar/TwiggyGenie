"""Shared FastAPI dependencies.

`Annotated` aliases rather than `Depends()` in parameter defaults: the default
form evaluates a function call at import time, which linters flag and which
makes a route signature harder to reuse. One alias here, imported everywhere.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session

#: One database session per request, closed afterwards. Commits stay explicit
#: in the service layer, because the transaction boundary is where the
#: confirmation-id guarantees live.
SessionDep = Annotated[AsyncSession, Depends(get_session)]
