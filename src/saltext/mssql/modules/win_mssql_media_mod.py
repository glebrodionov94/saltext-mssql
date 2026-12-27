"""One-shot, new-media native backups on a local Windows SQL Server."""

from contextlib import closing as _closing

from saltext.mssql.utils import _media
from saltext.mssql.utils._connection import connect as _connect
from saltext.mssql.utils._platform import is_windows as _is_windows

__virtualname__ = "win_mssql_media"


def __virtual__():
    if not _is_windows():
        return False, "win_mssql_media requires a Windows Minion"
    return __virtualname__


def backup_database(
    name,
    destination,
    description,
    retention_days,
    instance_name="MSSQLSERVER",
    timeout=600,
    test=True,
    confirm=False,
    preview_id=None,
):
    """Plan a full COPY_ONLY backup to a new local .bak with CHECKSUM.

    Preview returns a plan and preview_id. Apply requires that ID, test=False
    and confirm=True. Set description to 1-255 printable UTF-16 units and
    retention_days to an integer from 1 through 3650. Success on apply
    includes a verified header (not proof of recovery). On failure check
    phase and changed. Never reuse a destination, even after an error.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_media.backup_database name=Sales destination=C:/Lab/new.bak description=BeforeUpdate retention_days=7 test=True
    """
    report = dict(result=False, changed=False, phase="input", verified=False)
    try:
        _media.require(
            (test is True and confirm is False and preview_id is None)
            or (test is False and confirm is True and isinstance(preview_id, str) and preview_id),
            "Use test=True alone or test=False with confirm=True and preview_id",
        )
        plan = _media.inputs(name, destination, description, retention_days, instance_name, timeout)
        report["phase"] = "connect"
        with _closing(_connect(instance_name, __pillar__, 30, "master")) as conn:
            conn.timeout = timeout
            report["phase"] = "preflight"
            token = _media.preflight(conn, plan)
            if not test:
                _media.require(preview_id == token, "Preview no longer matches; preview again")
                _media.apply(conn, plan, report)
        report.update(
            result=True, phase="preview" if test else "complete", plan=plan, preview_id=token
        )
    except _media.Refusal as exc:
        report["error"] = str(exc)
    except Exception:
        report["error"] = "Native backup failed or returned incomplete metadata"
    return report
