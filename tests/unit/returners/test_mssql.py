import pytest

import saltext.mssql.returners.mssql_mod as mssql_returner


@pytest.fixture
def configure_loader_modules():
    module_globals = {
        "__salt__": {"this_does_not_exist.please_replace_it": lambda: True},
    }
    return {
        mssql_returner: module_globals,
    }


def test_replace_this_with_something_meaningful():
    assert "this_does_not_exist.please_replace_it" in mssql_returner.__salt__
    assert mssql_returner.__salt__["this_does_not_exist.please_replace_it"]() is True
