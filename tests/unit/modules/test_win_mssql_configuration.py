"""Unit tests for SQL Server configuration option states."""
from __future__ import annotations
import saltext.mssql.modules.win_mssql_configuration_mod as module

def test_set_option_requires_confirmation():
    result = module.set_option("max degree of parallelism", 8)
    assert result["result"] is False
    assert "confirm=True" in result["error"]["message"]
