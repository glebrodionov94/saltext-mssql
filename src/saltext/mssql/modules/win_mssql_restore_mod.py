"""Inspect backup files and preflight native SQL Server restore chains on a local Windows instance."""

from contextlib import closing as _closing

from saltext.mssql.utils import _restore
from saltext.mssql.utils._connection import connect as _connect
from saltext.mssql.utils._platform import is_windows as _is_windows

__virtualname__ = "win_mssql_restore"


def __virtual__():
    if not _is_windows():
        return False, "win_mssql_restore requires a Windows Minion"
    return __virtualname__


def file_list(source, position=1, instance_name="MSSQLSERVER", timeout=600):
    """List files in one backup set without restoring or verifying the database.

    Use a drive-qualified disk path and one-based position, or a supported native
    S3 URL with one set and no credentials. Timeout is 1-86400 seconds per query.
    Return result, device, position and files with logical and physical names,
    type, ID, size in bytes and presence. On failure return an error and no files.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_restore.file_list source=C:/Lab/base.bak position=2 timeout=60
    """
    try:
        _restore.validate_connection(instance_name, timeout)
        item = _restore.device(source, position)
        with _closing(_connect(instance_name, __pillar__, 30, "master")) as conn:
            conn.timeout = timeout
            files = _restore.file_inventory(conn, item)
        return dict(result=True, device="URL" if item["url"] else "DISK",
                    position=position, files=files)
    except _restore.Refusal as exc:
        return dict(result=False, files=[], error=str(exc))
    except Exception:
        return dict(result=False, files=[], error="Unable to read backup file metadata")


def restore_chain(name, source_database, media, move, stop_at=None, instance_name="MSSQLSERVER",
                  timeout=600, test=True, confirm=False):
    """Preview a checksummed full, optional differential and ordered log chain.

    Supply explicit source/position pairs and a destination for every logical file.
    Only test=False with confirm=True can restore to a new name. Never overwrites
    or resumes. Returns the plan, verified media, completed steps and recovery checks.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_restore.restore_chain name=Lab source_database=Sales media='[{source: C:/Lab/full.bak, position: 1}]' move='{Sales: D:/Lab/New.mdf, Sales_log: D:/Lab/New.ldf}' test=True
    """
    report = dict(result=False, plan=[], verified_media=[], completed_steps=[],
                  last_verified_step=None, recovered=None, checks={}, phase="input")
    try:
        _restore.require(type(test) is bool and type(confirm) is bool and (test or confirm),
                         "Use boolean test=True or test=False with confirm=True")
        media, move = _restore.inputs(name, source_database, media, move, instance_name, timeout)
        report["phase"] = "connect"
        with _closing(_connect(instance_name, __pillar__, 30, "master")) as conn:
            conn.timeout = timeout
            headers = _restore.preflight(conn, report, name, source_database, media, move, stop_at)
            if not test:
                _restore.apply(conn, report, name, media, move, headers)
        report.update(result=True, phase="preview" if test else "complete")
    except _restore.Refusal as exc:
        report["error"] = str(exc)
    except Exception:
        # Driver messages can contain SQL, media paths or connection details.
        report["error"] = "Native operation failed or returned incomplete metadata"
    return report
