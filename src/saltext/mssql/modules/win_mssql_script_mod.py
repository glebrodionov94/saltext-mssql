"""Bounded local SQL Server count probes and verified marker changes."""

from saltext.mssql.utils import _script
from saltext.mssql.utils._platform import is_windows as _is_windows

__virtualname__ = "win_mssql_script"


def __virtual__():
    if not _is_windows():
        return False, "win_mssql_script requires Windows"
    return __virtualname__


def get(database, get_sql, parameters=None, instance_name="MSSQLSERVER", timeout=5,
        statement_timeout=30):
    """Return result and a nonnegative value from one restricted COUNT(*) AS value.

    Supply SQL text or a local path/sha256 mapping and positional ODBC parameters.
    No arbitrary rows or secrets. The database must have saltext_mssql_reader.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_script.get database=Reports get_sql="SELECT COUNT(*) AS value FROM dbo.Markers WHERE id = ?" parameters='[7]'
    """
    return _script.run(__salt__, "get", instance_name, database, timeout, statement_timeout,
                       get_sql, parameters)


def test(database, test_sql, parameters=None, instance_name="MSSQLSERVER", timeout=5,
         statement_timeout=30):
    """Return result and compliant for a restricted count of exactly zero or one.

    Use a unique marker. Ambiguous results are errors, never permission to write.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_script.test database=Reports test_sql="SELECT COUNT(*) AS value FROM dbo.Markers WHERE id = ?" parameters='[7]'
    """
    return _script.run(__salt__, "test", instance_name, database, timeout, statement_timeout,
                       test_sql, parameters)


def apply(database, test_sql, set_sql, test_parameters=None, set_parameters=None,
          instance_name="MSSQLSERVER", timeout=5, statement_timeout=30, test=True, confirm=False):
    """Return result and planned or verified changes for a unique marker.

    Use a restricted count and matching parameterized INSERT or UPDATE, as text
    or separate pinned local files. Only test=False and confirm=True authorize
    one immediate write; no retries. A count of one is a no-op.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_script.apply database=Reports test_sql="SELECT COUNT(*) AS value FROM dbo.Markers WHERE id = ?" set_sql="INSERT INTO dbo.Markers (id) VALUES (?)" test_parameters='[7]' set_parameters='[7]' test=True
    """
    return _script.run(__salt__, "apply", instance_name, database, timeout, statement_timeout,
                       test_sql, test_parameters, set_sql, set_parameters, test, confirm)
