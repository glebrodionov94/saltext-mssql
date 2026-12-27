import pytest

from saltext.mssql.modules import win_mssql_mod as api
from saltext.mssql.utils import _odbc


@pytest.mark.parametrize("state", ["HYT00", "HYT01", "08001", "HY008", "S1T00", "28000", "invalid"])
def test_ping_reports_only_safe_sqlstate(monkeypatch, caplog, state):
    def fail():
        raise RuntimeError(state, "synthetic-private-diagnostic")

    def blocked(*args, **kwargs):
        _odbc._call("connection", fail)

    monkeypatch.setattr(api, "_query", blocked)
    result = api.ping()
    assert result["result"] is False
    assert "synthetic-private-diagnostic" not in repr(result) + caplog.text
    if state in ("28000", "invalid"):
        assert "sqlstate" not in result
    else:
        assert result["sqlstate"] == state
