import pytest
import salt.modules.test as testmod

import saltext.mssql.modules.mssql_mod as mssql_module
import saltext.mssql.states.mssql_mod as mssql_state


@pytest.fixture
def configure_loader_modules():
    return {
        mssql_module: {
            "__salt__": {
                "test.echo": testmod.echo,
            },
        },
        mssql_state: {
            "__salt__": {
                "mssql.example_function": mssql_module.example_function,
            },
        },
    }


def test_replace_this_with_something_meaningful():
    echo_str = "Echoed!"
    expected = {
        "name": echo_str,
        "changes": {},
        "result": True,
        "comment": f"The 'mssql.example_function' returned: '{echo_str}'",
    }
    assert mssql_state.exampled(echo_str) == expected
