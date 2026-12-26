"""Minimal JSONL returner for sanitized win_mssql job summaries."""
from __future__ import annotations
import json
import logging
import os
from datetime import datetime, timezone

log = logging.getLogger(__name__)

def _default_path():
    root = os.environ.get("ProgramData", r"C:\ProgramData")
    return os.path.join(root, "Salt", "var", "log", "win_mssql-returns.jsonl")

def returner(ret):
    """Append job metadata only; arbitrary payloads and secrets are excluded."""
    path = __opts__.get("win_mssql.returner.path", _default_path())
    summary = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "jid": ret.get("jid"),
        "id": ret.get("id"),
        "fun": ret.get("fun"),
        "success": ret.get("success"),
    }
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(summary, ensure_ascii=False) + "\n")
    except OSError as exc:
        log.error("Unable to write win_mssql returner output to %s: %s", path, exc)
        raise
