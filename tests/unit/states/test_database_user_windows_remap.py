"""Windows login remapping must not implicitly rename the database principal."""

import pytest

from saltext.mssql.states import win_mssql_database_user_mod as user
from tests.unit.states.test_principals import catalog as catalog_fixture
from tests.unit.states.test_principals import principal

catalog = catalog_fixture


@pytest.mark.parametrize("kind", ["U", "G"])
def test_windows_remap_preserves_database_name(catalog, kind):
    name = r"OLD\rep]orts"
    login = r"NEW\reports"
    row = principal(catalog, name, kind, db="Lab", login_name=name, authentication_type=3)
    target = principal(catalog, login, kind)
    desired = dict(settings={"login_name": login}, allow_remap=True)
    preview = user.present(name, "Lab", **desired)
    assert preview["result"] is None and preview["changes"]
    assert not catalog["writes"]

    catalog["opts"]["test"] = False
    assert user.present(name, "Lab", settings={"login_name": login})["result"] is False
    assert not catalog["writes"]
    catalog["apply"] = lambda sql: row.update(login_name=login, sid=target["sid"])
    applied = user.present(name, "Lab", **desired)
    assert applied["result"] is True and applied["changes"] == preview["changes"]
    repeat = user.present(name, "Lab", **desired)
    assert repeat["result"] is True and not repeat["changes"]
    assert catalog["writes"] == [
        ("Lab", r"ALTER USER [OLD\rep]]orts] WITH NAME = [OLD\rep]]orts], LOGIN = [NEW\reports]"),
    ]
