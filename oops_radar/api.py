"""Small FastAPI app on top of the graph. Run with: uvicorn oops_radar.api:app"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import queries, seed

DB_PATH = os.environ.get("OOPS_RADAR_DB", "data/oops_radar.rl")
STATIC = Path(__file__).resolve().parent.parent / "static"

@asynccontextmanager
async def lifespan(_: FastAPI):
    # build the sample store on first run so `uvicorn oops_radar.api:app` just works
    if not Path(DB_PATH).exists():
        if "OOPS_RADAR_DB" in os.environ:  # a store that was asked for by name is never replaced by sample data
            raise RuntimeError(f"No store at {DB_PATH}. Check OOPS_RADAR_DB, or build one with: python -m oops_radar ingest --help")
        Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
        seed.build(DB_PATH)
    yield


app = FastAPI(
    title="Oops Radar",
    description="Change a prompt, see what breaks. Before your users do.",
    lifespan=lifespan,
)


@app.get("/api/components")
def components() -> list[dict]:
    return queries.list_components(DB_PATH)


@app.get("/api/impact/{component_id}")
def impact(component_id: str, top: int = 8) -> dict:
    try:
        return queries.impact(DB_PATH, component_id, top=top)
    except KeyError:
        raise HTTPException(404, f"No component called {component_id!r}")


@app.get("/api/explain/{component_id}/{conversation_id}")
def explain(component_id: str, conversation_id: str) -> dict:
    try:
        return {"path": queries.explain(DB_PATH, component_id, conversation_id)}
    except KeyError:
        raise HTTPException(404, "That chat is not affected by this component")


@app.get("/")
def home() -> FileResponse:
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
