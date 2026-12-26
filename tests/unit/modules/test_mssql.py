import pytest
import salt.modules.test as testmod

import saltext.mssql.modules.mssql_mod as mssql_module


@pytest.fixture
def configure_loader_modules():
    module_globals = {
        "__salt__": {"test.echo": testmod.echo},
    }
    return {
        mssql_module: module_globals,
    }


def test_replace_this_with_something_meaningful():
    echo_str = "Echoed!"
    assert mssql_module.example_function(echo_str) == echo_str
