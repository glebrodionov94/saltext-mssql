"""Inspect and reconcile selected local SQL Server database options."""

from contextlib import closing

from saltext.mssql.utils import _database_options as _options
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_database_options"


def __virtual__():
    if not is_windows():
        return False, "win_mssql_database_options requires Windows"
    return __virtualname__


def info(name, instance_name="MSSQLSERVER"):
    """Return database metadata, compatibility_levels and properties on a supported build.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_database_options.info name=Lab instance_name=MSSQLSERVER
    """
    try:
        _options.ident(name)
        with closing(connect(instance_name, __pillar__, 15, name)) as conn:
            conn.timeout = 30
            return {"result": True, **_options.snapshot(conn, name)}
    except _options.Refusal as exc:
        return {"result": False, "error": str(exc)}
    except Exception:
        return {"result": False, "error": "Cannot read database options; check access and catalog"}


def manage(name, properties, instance_name="MSSQLSERVER", test=True, confirm=False):
    """Return a no-write plan or verified progress, including on partial failure.

    Apply requires test=False and confirm=True. Only existing local user databases
    are supported. Omitted properties are unmanaged.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_database_options.manage name=Lab properties='{"maxdop":2}' instance_name=MSSQLSERVER test=True
    """
    changes = {}
    if type(test) is not bool or type(confirm) is not bool or (not test and not confirm):
        return {
            "result": False,
            "changes": {},
            "error": "Apply requires test=False and confirm=True",
        }
    step = "preflight"
    try:
        _options.ident(name)
        with closing(connect(instance_name, __pillar__, 15, name)) as conn:
            conn.timeout = 30
            before = _options.snapshot(conn, name)
            todo = _options.plan(before, properties)
            if test:
                return {"result": True, "changes": {key: diff for key, diff, _ in todo}}
            for index, (step, diff, sql) in enumerate(todo):
                with closing(conn.cursor()) as cursor:
                    cursor.execute(sql)
                    while cursor.nextset():
                        pass
                after = _options.snapshot(conn, name)
                if (
                    any(
                        before["database"][k] != after["database"][k]
                        for k in ("database_id", "created", "version", "engine")
                    )
                    or _options.plan(after, properties) != todo[index + 1 :]
                ):
                    raise _options.Refusal(
                        f"Readback mismatch after {step}; inspect database options"
                    )
                changes[step] = diff
        return {"result": True, "changes": changes}
    except _options.Refusal as exc:
        return {"result": False, "changes": changes, "error": str(exc)}
    except Exception:
        return {
            "result": False,
            "changes": changes,
            "error": f"Database options failed at {step}; check permissions and verify current values",
        }
