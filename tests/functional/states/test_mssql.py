import pytest

pytestmark = [
    pytest.mark.requires_salt_states("mssql.exampled"),
]


@pytest.fixture
def mssql(states):
    return states.mssql


def test_replace_this_with_something_meaningful(mssql):
    echo_str = "Echoed!"
    ret = mssql.exampled(echo_str)
    assert ret.result
    assert not ret.changes
    assert echo_str in ret.comment
