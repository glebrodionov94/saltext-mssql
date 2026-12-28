"""Bounded local SQL Server count probes and verified marker changes."""

from saltext.mssql.utils import _script, _script_file, _script_marker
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
    one transactional write with a locked recheck; no retries. Inspect phase
    and outcome before retrying. A count of one is a no-op.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_script.apply database=Reports test_sql="SELECT COUNT(*) AS value FROM dbo.Markers WHERE id = ?" set_sql="INSERT INTO dbo.Markers (id) VALUES (?)" test_parameters='[7]' set_parameters='[7]' test=True
    """
    report = _script.run(__salt__, "apply", instance_name, database, timeout, statement_timeout,
                         test_sql, test_parameters, set_sql, set_parameters, test, confirm, __pillar__)
    if not report["result"] and "phase" not in report:
        report["phase"] = "validate" if report["error_type"] == "InvalidInput" else "read"
        report["outcome"] = "failed"
    return report


def execute_file(source, database="master", instance_name="MSSQLSERVER", saltenv="base",
                 encoding="auto", timeout=300, source_hash=None, confirm=False, test=False):
    """Preview or execute a trusted SQL file under the configured local login.

    Use a fixed-drive absolute .sql path or salt:// URL in the given saltenv.
    Protect the source and cache directories. Optionally pin the raw bytes with
    source_hash (plain SHA-256 hex). Auto detects UTF-8 and BOM-marked UTF-16;
    specify utf-16-le or utf-16-be for unmarked UTF-16. Limit: 8 MiB, 10,000
    batches including GO repeats (1 to 100). GO accepts trailing -- comments.
    No sqlcmd commands or variable expansion; Agent tokens remain literal.

    test=True reads and parses only, without validating SQL against a server.
    Otherwise confirm=True executes arbitrary SQL immediately on one autocommit
    session. No automatic rollback or retry. Timeout is a shared ODBC budget
    in seconds (1 to 86400), not a hard process deadline. Returns a dictionary
    with result, sha256, phase, outcome, batches_completed and comment; batches counts planned executions,
    not committed writes. No SQL text, provider errors or row data are returned.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_script.execute_file source=salt://db/setup.sql database=Reports test=True
    """
    return _script_file.run(__salt__, __pillar__, source, database, instance_name, saltenv,
                            encoding, timeout, source_hash, confirm, test)


def history(name, database="master", instance_name="MSSQLSERVER"):
    """Read the local file state marker and recent transitions without SQL.

    ``result`` describes the lookup, not SQL success. A missing marker is null.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_script.history name=install-admin-procedures
    """
    try:
        if not all(isinstance(v, str) and v.strip() for v in (instance_name, database, name)):
            raise ValueError
        path = _script_marker.marker_path(__opts__["cachedir"], instance_name, database, name)
        return dict(result=True, marker=_script_marker.current(path),
                    transitions=_script_marker.transitions(path))
    except (KeyError, TypeError, ValueError, OSError):
        return dict(result=False, comment="Cannot read the private SQL script cache")
