"""Manage local Report Server catalog timeouts."""

__virtualname__ = "win_mssql_rs_catalog"
_MANAGE = "win_mssql_rs_catalog.manage_timeouts"


def __virtual__():
    if _MANAGE not in __salt__:
        return False, "Report Server timeout management is unavailable"
    return __virtualname__


def timeouts(name, logon_timeout=None, query_timeout=None, confirm=False):
    """
    Reconcile selected catalog timeouts in seconds on SSRS or PBIRS.

    Preview reports only drift, unchanged settings succeed without writes.
    Set confirm=True to authorize changes. Failure preserves verified changes.

    .. code-block:: yaml

        SSRS:
          win_mssql_rs_catalog.timeouts:
            - query_timeout: 60
            - confirm: true
    """
    ret = {"name": name, "result": False, "changes": {}, "comment": "Catalog check failed"}
    try:
        report = __salt__[_MANAGE](
            name=name,
            logon_timeout=logon_timeout,
            query_timeout=query_timeout,
            confirm=confirm,
            test=__opts__.get("test", False),
        )
        ret.update(
            result=report["result"],
            changes=report["changes"],
            comment=report.get("error") or report.get("comment", ""),
        )
    except Exception:
        ret["comment"] = "Cannot verify local catalog timeouts; inspect before retrying"
    return ret
