import pytest

import saltext.mssql.grains.mssql_mod as mssql_grain


@pytest.fixture
def configure_loader_modules():
    module_globals = {
        "__opts__": {"this_does_not_exist_please_replace_it": True},
    }
    return {
        mssql_grain: module_globals,
    }


def test_replace_this_with_something_meaningful():
    assert "this_does_not_exist_please_replace_it" in mssql_grain.__opts__
    assert mssql_grain.__opts__["this_does_not_exist_please_replace_it"] is True
