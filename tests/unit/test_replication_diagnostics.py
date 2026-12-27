"""Exercise the replication report through the sanitized ODBC boundary."""

from unittest.mock import Mock

import pytest

from saltext.mssql.utils import _odbc
from saltext.mssql.utils import _replication


@pytest.mark.parametrize(
    "code,expected",
    [
        (21028, "missing_components"),
        (229, "permission_denied"),
        (300, "permission_denied"),
        (207, "unavailable"),
    ],
)
def test_replication_probe_classification(code, expected, monkeypatch, caplog):
    diagnostic = (
        "[42000] [Microsoft][ODBC Driver 17 for SQL Server][SQL Server]"
        f"private-marker ({code}) (SQLExecDirectW); [42000] private-marker (22001)"
    )
    cursor = Mock()
    cursor.execute.side_effect = RuntimeError("42000", diagnostic)
    conn = Mock()
    conn.cursor.return_value = _odbc._Cursor(cursor)
    original = _replication._rows

    def read(connection, query):
        if "SYSUTCDATETIME" in query:
            return [{"observed_at_utc": "now", "is_admin": 1, "unsafe_link": 0}]
        if "sp_get_distributor" in query:
            return [{"installed": 0, "distribution server": None}]
        if "sp_MS_replication_installed" in query:
            return original(connection, query)
        return []

    monkeypatch.setattr(_replication, "_rows", read)
    result = _replication.report(conn)
    if expected == "missing_components":
        assert result["status"] == expected and not result["issues"]
    else:
        assert result["status"] == "partial"
        assert result["issues"] == [{"section": "components", "database": None, "reason": expected}]
    cursor.execute.assert_called_once()
    assert "private-marker" not in repr(result) + caplog.text


@pytest.mark.parametrize(
    "operation,state,detail,category",
    [
        ("statement", "42000", "(229) (SQLExecDirectW)", "permission_denied"),
        ("statement", "42000", "(21028) (SQLExecDirectW)", "replication_not_installed"),
        ("row fetch", "42000", "(916) (SQLFetch)", "permission_denied"),
        ("next result", "42000", "(297) (SQLMoreResults)", "permission_denied"),
        ("statement", "42000", "(21028) in query (207) (SQLExecDirectW)", None),
        ("statement", "42000", "(229) (SQLExecDirectW); (207) (SQLExecDirectW)", None),
        ("connection", "42000", "(229) (SQLExecDirectW)", None),
        ("statement", "42S22", "(229) (SQLExecDirectW)", None),
        ("statement", "42000", "(229)", None),
    ],
)
def test_only_safe_category_survives(operation, state, detail, category):
    diagnostic = (
        "[42000] [Microsoft][ODBC Driver 18 for SQL Server][SQL Server]private-marker " + detail
    )
    provider = Mock(side_effect=RuntimeError(state, diagnostic))
    with pytest.raises(_odbc.ODBCError) as caught:
        _odbc._call(operation, provider)
    exc = caught.value
    assert exc.classification == category
    assert exc.args == (f"ODBC {operation} failed",)
    assert exc.__context__ is exc.__cause__ is None
    assert "private-marker" not in repr(exc) + repr(vars(exc))


def test_other_driver_diagnostics_are_not_native_codes():
    text = "[42000] [Microsoft][ODBC Driver Other]private-marker (21028) (SQLExecDirectW)"
    assert _odbc._failure("statement", RuntimeError("42000", text)).classification is None
