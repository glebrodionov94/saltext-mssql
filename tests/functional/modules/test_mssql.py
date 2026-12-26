import pytest

pytestmark = [
    pytest.mark.requires_salt_modules("mssql.example_function"),
]


@pytest.fixture
def mssql(modules):
    return modules.mssql


def test_replace_this_with_something_meaningful(mssql):
    echo_str = "Echoed!"
    res = mssql.example_function(echo_str)
    assert res == echo_str
