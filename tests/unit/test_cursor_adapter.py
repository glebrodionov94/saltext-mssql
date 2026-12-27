"""Exercise real ODBC wrappers and their consumers with a synthetic provider."""

from unittest.mock import Mock

import pytest

from saltext.mssql.utils import _health
from saltext.mssql.utils import _monitoring
from saltext.mssql.utils import _odbc
from saltext.mssql.utils import _query


@pytest.fixture
def adapter():
    provider = Mock()
    raw = provider.connect.return_value.cursor.return_value
    raw.nextset.return_value = None
    return _odbc.open_connection(provider, "fixture", timeout=5), raw


@pytest.mark.parametrize("row, allowed", [(("Lab", "saltext_mssql_reader"), True), (None, False)])
def test_read_context_requires_proof_row(adapter, row, allowed):
    connection, raw = adapter
    raw.fetchone.return_value = row
    assert _query._restrict(connection.cursor(), "Lab") is allowed
    raw.fetchone.assert_called_once_with()


@pytest.mark.parametrize("row, expected", [((0,), (0,)), (None, "unconfigured")])
def test_health_reads_probe_and_target(adapter, row, expected):
    connection, raw = adapter
    raw.fetchone.side_effect = [("ready",), row]
    assert _health.read(connection.cursor(), "endpoint", {"target": "Lab"}) == expected


@pytest.mark.parametrize("method, args", [("fetchone", ()), ("fetchmany", (7,))])
def test_fetch_sanitizes_provider_failure(adapter, caplog, method, args):
    connection, raw = adapter
    fetch = getattr(raw, method)
    fetch.side_effect = RuntimeError("sensitive-provider-detail")
    with pytest.raises(_odbc.ODBCError, match="^ODBC row fetch failed$") as error:
        getattr(connection.cursor().execute("SELECT 1"), method)(*args)
    fetch.assert_called_once_with(*args)
    assert error.value.__cause__ is error.value.__context__ is None
    assert "sensitive-provider-detail" not in caplog.text


@pytest.mark.parametrize("rows, expected", [([("instance", 3)], {"instance": 3.0}), ([], {})])
def test_monitoring_uses_bounded_fetch(adapter, monkeypatch, rows, expected):
    connection, raw = adapter
    raw.fetchmany.return_value = rows
    monkeypatch.setattr(_monitoring._connection, "connect", lambda **kwargs: connection)
    opts = {"instance_name": "MSSQLSERVER", "timeout": 5}
    assert _monitoring._sample("instance", opts, {}) == expected
    raw.fetchmany.assert_called_once_with(33)  # Allow one additional row to detect a duplicate observation
