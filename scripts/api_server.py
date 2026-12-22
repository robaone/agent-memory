"""
Agent Memory API Server
=======================
Optional lightweight HTTP wrapper around your local assistant_memory.db.

Install optional API dependencies and run:
    pip install fastapi uvicorn
    python3 scripts/api_server.py

Listens on 127.0.0.1:8741 by default (configurable via AGENT_MEMORY_HOST and
AGENT_MEMORY_PORT). Accessible across a private network (for example Tailscale)
via tailscale serve or a local reverse proxy.

Note: This server has no built-in authentication. Bind it to localhost or a
trusted private network interface only.

Endpoints:
    GET  /health   -- health check, returns {"status": "ok"}
    POST /record   -- record a new event (wraps record_event.py)
    POST /query    -- query events with filters (wraps query_events.py)
    POST /sql      -- ad-hoc read-only SQL (wraps query_database.py)
"""

import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

# Ensure the local script directory is in the import search path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
import uvicorn

from record_event import record_event
from query_events import query_events
from query_database import query_database

logger = logging.getLogger("agent_memory.api")

HOST = os.getenv("AGENT_MEMORY_HOST", "127.0.0.1")
PORT = int(os.getenv("AGENT_MEMORY_PORT", "8741"))
MAX_QUERY_LIMIT = 1000
MAX_SQL_LENGTH = 10000
MAX_PAYLOAD_BYTES = 65536
MAX_TAGS_COUNT = 100

app = FastAPI(
    title="Agent Memory API",
    description="HTTP wrapper for local assistant_memory.db",
    version="1.1.0",
)


class RecordRequest(BaseModel):
    type: str = Field(..., min_length=1, max_length=128, description="Event category, e.g. expense, journal, health")
    tags: List[str] = Field(default_factory=list)
    payload: Dict[str, Any] = Field(default_factory=dict)
    source_id: Optional[str] = Field(default=None, max_length=512)
    fingerprint: Optional[str] = Field(default=None, max_length=256)
    timestamp: Optional[str] = None  # YYYY-MM-DD or YYYY-MM-DD HH:MM:SS


class QueryRequest(BaseModel):
    type: Optional[str] = Field(default=None, max_length=128)
    tags: Optional[List[str]] = None
    payload_contains: Optional[Dict[str, Any]] = None
    since: Optional[str] = None  # YYYY-MM-DD or YYYY-MM-DD HH:MM:SS
    until: Optional[str] = None
    limit: int = Field(default=100, ge=1, le=MAX_QUERY_LIMIT)


class SqlRequest(BaseModel):
    sql: str = Field(..., min_length=1, max_length=MAX_SQL_LENGTH, description="Single SELECT (or WITH ... SELECT) statement")
    params: Optional[List[Any]] = None
    limit: int = Field(default=100, ge=1, le=MAX_QUERY_LIMIT)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/record")
def api_record(req: RecordRequest):
    try:
        if len(req.tags) > MAX_TAGS_COUNT:
            raise ValueError(f"tags must contain at most {MAX_TAGS_COUNT} entries.")
        if len(json.dumps(req.payload).encode("utf-8")) > MAX_PAYLOAD_BYTES:
            raise ValueError(f"payload exceeds maximum size of {MAX_PAYLOAD_BYTES} bytes.")
        event_id = record_event(
            event_type=req.type,
            tags=req.tags,
            payload=req.payload,
            source_id=req.source_id,
            fingerprint=req.fingerprint,
            timestamp=req.timestamp,
        )
        return {"ok": True, "id": event_id}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        logger.exception("Unhandled error in /record")
        raise HTTPException(status_code=500, detail="record failed")


@app.post("/query")
def api_query(req: QueryRequest):
    try:
        if req.tags is not None and len(req.tags) > MAX_TAGS_COUNT:
            raise ValueError(f"tags must contain at most {MAX_TAGS_COUNT} entries.")
        result = query_events(
            event_type=req.type,
            tags=req.tags,
            payload_contains=req.payload_contains,
            since=req.since,
            until=req.until,
            limit=req.limit,
        )
        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        logger.exception("Unhandled error in /query")
        raise HTTPException(status_code=500, detail="query failed")


@app.post("/sql")
def api_sql(req: SqlRequest):
    try:
        result = query_database(
            sql=req.sql,
            params=req.params or [],
            limit=req.limit,
        )
        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        logger.exception("Unhandled error in /sql")
        raise HTTPException(status_code=500, detail="sql failed")


if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT)
