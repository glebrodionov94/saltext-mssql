import pytest

import saltext.mssql.beacons.mssql_mod as mssql_beacon


@pytest.fixture
def configure_loader_modules():
    module_globals = {
        "__salt__": {"this_does_not_exist.please_replace_it": lambda: True},
    }
    return {
        mssql_beacon: module_globals,
    }


def test_replace_this_with_something_meaningful():
    assert "this_does_not_exist.please_replace_it" in mssql_beacon.__salt__
    assert mssql_beacon.__salt__["this_does_not_exist.please_replace_it"]() is True
