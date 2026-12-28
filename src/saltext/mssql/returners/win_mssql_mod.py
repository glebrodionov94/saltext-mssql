"""Append versioned, allowlisted fleet summaries; never serialize raw Salt returns."""
import json
import logging
import os
import re
import threading

from saltext.mssql.utils import _fleet

__virtualname__ = "win_mssql"
log = logging.getLogger(__name__)
_lock = threading.Lock()
_STATES = ("state.apply", "state.sls", "state.highstate", "state.single", "state.orchestrate")


def __virtual__():
    return __virtualname__


def _default_path():
    root = os.environ.get("ProgramData", r"C:\ProgramData")
    return os.path.join(root, "Salt", "var", "log", "win_mssql-returns.jsonl")


def _identifier(value, pattern):
    return value if isinstance(value, str) and re.fullmatch(pattern, value) else None


def _state_results(payload):
    if isinstance(payload, dict):
        if "result" in payload and not isinstance(payload["result"], (dict, list)):
            yield payload["result"]
            if {"name", "comment", "changes"} <= payload.keys():
                return  # Complete State row: extra fields are metadata.
            # Orchestration wrappers can report their own success alongside
            # nested minion results. A state's changes are opaque user data.
            for key, value in payload.items():
                if key not in ("result", "changes", "comment", "name", "warnings", "__data__"):
                    yield from _state_results(value)
        else:
            for value in payload.values():
                yield from _state_results(value)
    elif isinstance(payload, list):
        for value in payload:
            yield from _state_results(value)


def _summary(ret, fun):
    payload = ret.get("return")
    ok = not ret.get("retcode") and ret.get("success", True) is True
    summary = {
        "schema_version": 1,
        "timestamp": _fleet.timestamp(),
        "jid": _identifier(ret.get("jid"), r"[0-9]{1,32}"),
        "id": _identifier(ret.get("id"), r"[\w.@-]{1,255}"),
        "fun": fun,
    }
    if fun in _STATES:
        results = list(_state_results(payload))
        summary["failed_states"] = sum(result is False for result in results)
        ok = ok and bool(results) and all(result is True or result is None for result in results)
    else:
        ok = ok and isinstance(payload, dict) and payload.get("result") is True
        if fun == "win_mssql.inventory":
            items = _fleet.instances(payload) if isinstance(payload, dict) else None
            summary["instances"] = items or []
            ok = ok and items is not None
        else:
            instance = payload.get("instance_name") if isinstance(payload, dict) else None
            summary["instance_name"] = _identifier(instance, r"[\w$#-]{1,128}")
            if fun == "win_mssql.ping":
                ok = ok and payload.get("connected") is True
    summary["success"] = ok
    return summary


def _append(path, line):
    # A separate, fixed-offset lock survives log rotation. Closing releases it.
    with _lock, open(path + ".lock", "a+b") as guard:
        if os.name == "nt":
            import msvcrt

            guard.seek(0)
            msvcrt.locking(guard.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(guard, fcntl.LOCK_EX)
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(line)


def returner(ret):
    """Append one supported summary; propagate I/O errors without logging payloads."""
    fun = ret.get("fun")
    if fun not in _STATES + ("win_mssql.inventory", "win_mssql.ping", "win_mssql.server_info"):
        return
    path = os.fspath(__opts__.get("win_mssql.returner.path", _default_path()))
    line = json.dumps(_summary(ret, fun)) + "\n"
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        _append(path, line)
    except OSError:
        log.error("Unable to append win_mssql job summary")
        raise
