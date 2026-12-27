"""Asynchronous SQL Server replication monitoring."""
from saltext.mssql.utils import _monitoring
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_replication"


def __virtual__():
    if not is_windows():
        return False, "Local SQL Server monitoring requires Windows"
    return __virtualname__


def validate(config):
    """Validate the local target and polling policy."""
    return _monitoring.validate("replication", config)


def beacon(config):
    """Collect completed transitions and schedule a bounded read."""
    return _monitoring.poll("replication", config, __context__, __salt__)
