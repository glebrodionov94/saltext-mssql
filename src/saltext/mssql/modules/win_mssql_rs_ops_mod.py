"""Read-only local report service diagnostics."""

from saltext.mssql.utils import _rs_ops_provider as _local
from saltext.mssql.utils import _rs_ops as _ops
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_rs_ops"


def __virtual__():
    if not is_windows():
        return False, "Report diagnostics require a local Windows Minion"
    return __virtualname__


def diagnostics(name="SSRS", limit=32):
    """
    Return local SSRS or PBIRS registration and SCM status, not HTTP reachability.

    Inspect metadata for at most 1-128 directory entries. No contents or paths
    are returned. A missing product is not an error.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_ops.diagnostics name=SSRS limit=32
    """
    try:
        if type(limit) is not int or not 1 <= limit <= 128:
            return {"result": False, "error": "Expected an integer limit from 1 to 128"}
        data = _local.registration(name)
    except Exception:
        return {"result": False, "error": "Check SSRS or PBIRS registration and local read rights"}
    data["web_accessible"] = None
    if data["installed"]:
        try:
            data.update(_ops.metadata(data["name"], limit))
        except Exception:
            return {"result": False, **data, "error": "Check local configuration and log metadata"}
    return {"result": True, **data}
