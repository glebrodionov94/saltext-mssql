"""Translate explicitly classified, sanitized provider outcomes to Salt states."""

_SUCCESS = {"planned", "applied", "noop", "accepted"}
_FAILURE = {"failed", "partial", "uncertain"}


def outcome(status, comment, delta=None, *, code=None, stage=None, **metadata):
    """Use a proposed delta only for planned; otherwise supply confirmed facts only."""
    if delta is None:
        delta = {}
    if not isinstance(delta, dict) or status not in _SUCCESS | _FAILURE:
        raise ValueError("Invalid operation outcome")
    if not isinstance(comment, str) or metadata.keys() & {"result", "plan", "changes", "error"}:
        raise ValueError("Invalid operation metadata")
    if bool(delta) != (status in {"planned", "applied", "partial"}) and status != "uncertain":
        raise ValueError("Invalid operation delta")
    reply = dict(metadata, status=status, result=status in _SUCCESS, comment=comment, changes={})
    reply["plan" if status == "planned" else "changes"] = delta
    if status in _FAILURE:
        reply["error"] = {
            "code": code or ("unknown_outcome" if status == "uncertain" else "apply_failed"),
            "stage": stage or "apply",
            "message": comment,
            "retryable": False,
        }
    return reply


def state(name, reply, test):
    """Translate a synchronous operation; never treat submission as completion."""
    invalid = dict(name=name, result=False, changes={}, comment="Invalid operation response")
    if type(test) is not bool or not isinstance(reply, dict):
        return invalid
    status = reply.get("status")
    allowed = {"planned", "noop", "failed"} if test else _FAILURE | {"noop", "applied"}
    if not isinstance(status, str) or status not in allowed:
        return invalid
    if reply.get("result") is not (status in _SUCCESS) or not isinstance(reply.get("comment"), str):
        return invalid
    if (status == "planned") != ("plan" in reply) or (test and reply.get("changes") != {}):
        return invalid
    if status in _SUCCESS and "error" in reply:
        return invalid
    delta = reply.get("plan", reply.get("changes"))
    if not isinstance(delta, dict):
        return invalid
    if status != "uncertain" and bool(delta) != (status in {"planned", "applied", "partial"}):
        return invalid
    return dict(name=name, result=None if status == "planned" else reply["result"],
                changes=delta, comment=reply["comment"])
