"""Privacy and Salt return contracts for the shared instance state adapter."""

import pytest

from saltext.mssql.utils import _instance_state


@pytest.mark.parametrize("preview", [False, True])
def test_unexpected_exception_is_private(preview, caplog):
    def fail(**kwargs):
        raise RuntimeError("provider failure: SYNTHETIC_SECRET")

    result = _instance_state.apply("lab", fail, {"test": preview})

    assert "SYNTHETIC_SECRET" not in repr(result)
    assert "SYNTHETIC_SECRET" not in caplog.text
    assert result == {
        "name": "lab",
        "result": False,
        "changes": {},
        "comment": "SQL Server operation failed unexpectedly. Check the target before retrying.",
    }


def test_reported_error_preserves_partial_changes_and_restart():
    def partial(**kwargs):
        return {
            "result": False,
            "changes": {"account": "updated"},
            "error": "Verification failed",
            "comment": "Account updated",
            "restart_required": True,
        }

    assert _instance_state.apply("lab", partial, {}) == {
        "name": "lab",
        "result": False,
        "changes": {"account": "updated"},
        "comment": "Verification failed",
        "restart_required": True,
    }


@pytest.mark.parametrize(
    "opts, response, expected_comment",
    [
        ({}, {"result": True}, ""),
        ({"test": True}, {"result": None, "comment": "Planned"}, "Planned"),
    ],
)
def test_state_defaults_and_preview(opts, response, expected_comment):
    calls = []

    def manage(**kwargs):
        calls.append(kwargs)
        return response

    result = _instance_state.apply("lab", manage, opts, instance_name="MSSQLSERVER")

    preview = opts.get("test", False)
    assert calls == [{"test": preview, "confirm": not preview, "instance_name": "MSSQLSERVER"}]
    assert result == {
        "name": "lab",
        "result": response["result"],
        "changes": {},
        "comment": expected_comment,
    }
