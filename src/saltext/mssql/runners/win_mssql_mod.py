"""Salt runners for aggregating local SQL Server Minion results."""
from __future__ import annotations

__virtualname__ = "win_mssql"

def __virtual__():
    if "publish.publish" not in __salt__:
        return False, "The Salt publish runner is required by win_mssql runners"
    return __virtualname__

def inventory(tgt="*", expr_form="glob", timeout=30):
    """Collect local SQL Server inventories from matching Minions.

    This runner never opens SQL connections. Each Minion queries only instances
    installed on its own host.
    """
    return __salt__["publish.publish"](
        tgt, "win_mssql.inventory", expr_form=expr_form, timeout=timeout
    )
