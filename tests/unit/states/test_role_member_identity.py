"""A principal rename between member enumeration and lookup is not edge drift."""

import pytest

from saltext.mssql.states import win_mssql_database_role_mod as dbrole
from saltext.mssql.states import win_mssql_role_mod as role

from .test_principals import catalog as catalog
from .test_principals import principal


@pytest.mark.parametrize("database", [None, "Lab"])
@pytest.mark.parametrize("add", [False, True])
def test_member_rename_requires_consistent_catalog(catalog, database, add):
    db = database or "master"
    state = dbrole if database else role
    kwargs = {"database": database} if database else {}
    principal(catalog, "team", "R", db)
    target = principal(catalog, "app", db=db)
    catalog["member_rows"] = [{"name": "old", "member_principal_id": target["principal_id"]}]
    operation = state.member_present if add else state.member_absent
    if not add:
        kwargs["allow_remove"] = True
    for preview in (True, False):
        catalog["opts"]["test"] = preview
        result = operation("team", "app", **kwargs)
        assert result["result"] is False and not result["changes"]
        assert not catalog["writes"]

    # A fresh consistent snapshot permits an ordinary direct-edge change.
    del catalog["member_rows"]
    if not add:
        catalog["members"].add("app")
    catalog["opts"]["test"] = True
    preview = operation("team", "app", **kwargs)
    assert preview["result"] is None and not catalog["writes"]
    catalog["opts"]["test"] = False
    update = catalog["members"].add if add else catalog["members"].remove
    catalog["apply"] = lambda sql: update("app")
    applied = operation("team", "app", **kwargs)
    assert applied["result"] is True and applied["changes"] == preview["changes"]
    repeat = operation("team", "app", **kwargs)
    assert repeat["result"] is True and not repeat["changes"]
    assert len(catalog["writes"]) == 1
