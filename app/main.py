"""FastAPI entrypoint.

Vercel looks for a `FastAPI` instance named `app`; `pyproject.toml` points at
`app.main:app`. One process serves the REST API, `/mcp` and (later) the Genie
chat, which is decision D6 — one URL to keep alive, and no CORS between the
UI and the API.

Deliberately no top-level middleware: Vercel keeps static files inside the
function instead of promoting them to the CDN when a FastAPI app has any, and
the Genie build will be served from here.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from app.api import auth as auth_router
from app.api import commerce as commerce_router
from app.api import eval as eval_router
from app.api import genie as genie_router
from app.api import group as group_router
from app.config import get_settings
from app.mcp_server.server import mcp_app

settings = get_settings()
UI_FILE = Path(__file__).resolve().parent.parent / "frontend" / "index.html"

app = FastAPI(
    title="Twiggy Genie",
    description="Order food from any AI assistant over MCP.",
    version="0.1.0",
    # The MCP session manager starts and stops with the app. Without this the
    # transport raises on the first request.
    lifespan=mcp_app.lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # MCP's Streamable HTTP transport reads this header on the client side; a
    # browser cannot see it unless it is explicitly exposed.
    expose_headers=["Mcp-Session-Id"],
)

app.include_router(eval_router.router)
app.include_router(auth_router.router)
app.include_router(commerce_router.router)
app.include_router(genie_router.router)
app.include_router(group_router.router)


@app.get("/", include_in_schema=False)
async def genie_ui() -> FileResponse:
    """Serve the Genie chat UI.

    A plain file rather than Vercel's `public/` directory or `app.frontend()`:
    both promote assets to the CDN, and Vercel disables that promotion
    whenever an app has top-level middleware — which this one does, for CORS.
    One route is simpler than fighting that.
    """
    return FileResponse(UI_FILE)


@app.get("/healthz", tags=["ops"], summary="Liveness probe")
async def healthz() -> dict[str, str]:
    """Cheap and dependency-free.

    Deliberately does **not** touch the database: this answers "is the
    function up", and a health check that wakes a scale-to-zero Postgres on
    every call would burn the compute allowance it is meant to protect.
    """
    return {"status": "ok"}


# Mounted last and at the root, on purpose. Routes declared above are matched
# first, so this only ever receives "/mcp". Mounting at "/mcp" instead would
# make Starlette redirect a POST to "/mcp" -> "/mcp/" with a 307, and the
# contract path is "/mcp" exactly.
app.mount("/", mcp_app)
