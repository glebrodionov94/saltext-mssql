"""Read-only local SQL Server clocks, services and feature gates."""

from contextlib import closing

from saltext.mssql.utils import _fact_services
from saltext.mssql.utils import _facts
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_facts"


def __virtual__():
    if not is_windows():
        return False, "SQL Server facts require Windows"
    return __virtualname__


def _read(instance_name, sql, timeout):
    with closing(connect(instance_name, __pillar__, 5, "master")) as conn:
        conn.timeout = timeout
        with closing(conn.cursor()) as cursor:
            cursor.execute(sql)
            return cursor.fetchone()


def clock(instance_name="MSSQLSERVER", function="SYSDATETIME", statement_timeout=600):
    """
    Return a SQL clock reading as ISO 8601 text with SQL type and zone.
    Only the five documented time functions are allowed. The statement
    timeout is an integer from 1 to 3600 seconds, independent of login.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_facts.clock instance_name=MSSQLSERVER function=SYSUTCDATETIME
    """
    if not isinstance(function, str) or function.upper() not in _facts.CLOCKS:
        return dict(result=False, error="Unsupported clock function")
    if type(statement_timeout) is not int or not 1 <= statement_timeout <= 3600:
        return dict(result=False, error="Invalid statement timeout")
    function = function.upper()
    try:
        sql = f"SELECT CONVERT(varchar(40), {function}(), 126)"
        (value,) = _read(instance_name, sql, statement_timeout)
        return dict(result=True, instance_name=instance_name, function=function,
                    **_facts.clock_value(function, value))
    except Exception:
        return dict(result=False, error="SQL clock unavailable")


def features(instance_name="MSSQLSERVER", source="server"):
    """
    Return the major version, edition, per-feature eligibility and setup flag
    lifetimes. Eligibility does not establish installation, rights or readiness.
    Use source=registry for fresh local Setup data without SQL access.
    Unknown versions and editions fail closed.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_facts.features instance_name=MSSQLSERVER
    """
    try:
        if source == "registry":
            report = _facts.registry_report(instance_name)
            return dict(result=True, source=source, instance_name=instance_name, **report)
        if source != "server":
            return dict(result=False, error="Use server or registry source")
        sql = (
            "SELECT CONVERT(varchar(32), SERVERPROPERTY('ProductVersion')), "
            "CONVERT(nvarchar(128), SERVERPROPERTY('Edition')), "
            "CONVERT(int, SERVERPROPERTY('EngineEdition'))"
        )
        version, edition, code = _read(instance_name, sql, 15)
        report = _facts.feature_report(version, edition, code)
        return dict(result=True, source="server", instance_name=instance_name, **report)
    except Exception:
        return dict(result=False, error="SQL version or edition unavailable or unsupported")


def services(instance_name=None, service_type=None):
    """
    Return local SQL WMI services with SCM status, including stopped services.
    Specify exact instance names or service types as strings or lists.
    Instance filters exclude shared services. Requires local CIM read rights.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_facts.services service_type=DatabaseEngine
    """
    try:
        names, types = _fact_services.filters(instance_name, service_type)
    except ValueError:
        return dict(result=False, error="Invalid instance or service type filter")
    try:
        return dict(result=True, services=_fact_services.inventory(names, types))
    except Exception:
        return dict(result=False, error="Local SQL service inventory unavailable")
