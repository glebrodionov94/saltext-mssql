"""Shared mutation outcomes and Salt's distinct preview contract."""
import importlib

import pytest

DELTA = {"enabled": {"old": False, "new": True}}


@pytest.mark.parametrize("status, test, expected", [
    ("planned", True, None), ("noop", True, True), ("noop", False, True),
    ("applied", False, True), ("failed", False, False),
    ("partial", False, False), ("uncertain", False, False),
])
def test_translation(status, test, expected):
    op = importlib.import_module("saltext.mssql.utils._operation")
    delta = DELTA if status in {"planned", "applied", "partial"} else {}
    result = op.outcome(status, "safe", delta)
    assert result["result"] is (expected is not False)
    assert result["changes"] == ({} if test else delta)
    assert result.get("plan", {}) == (delta if test else {})
    if expected is False:
        assert result["error"]["retryable"] is False
    assert op.state("label", result, test) == {
        "name": "label", "result": expected, "changes": delta, "comment": "safe"
    }


@pytest.mark.parametrize("test,status", [(1, "planned"), (False, "planned"),
                                         (True, "applied"), (True, "partial"), (False, "accepted")])
def test_inconsistent_response(test, status):
    op = importlib.import_module("saltext.mssql.utils._operation")
    reply = op.outcome(status, "canary", {} if status == "accepted" else DELTA)
    ret = op.state("label", reply, test)
    assert ret["result"] is False and ret["changes"] == {} and "canary" not in repr(ret)
