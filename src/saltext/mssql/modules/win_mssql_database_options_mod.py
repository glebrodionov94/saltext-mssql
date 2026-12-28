"""Inspect and reconcile selected local SQL Server database options."""

from contextlib import closing

from saltext.mssql.utils import _database_options as _options
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._database import progress as _progress
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_database_options"


def __virtual__():
    if not is_windows():
        return False, "win_mssql_database_options requires Windows"
    return __virtualname__


def info(name, instance_name="MSSQLSERVER"):
    """Return database metadata, compatibility_levels and properties on a supported build.
    Pass nonempty settings to manage; omitted explains excluded properties.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_database_options.info name=Lab instance_name=MSSQLSERVER
    """
    try:
        _options.ident(name)
        with closing(connect(instance_name, __pillar__, 15, name)) as conn:
            conn.timeout = 30
            current = _options.snapshot(conn, name, instance_name)
            return {"result": True, **current, **_options.projection(current)}
    except _options.Refusal as exc:
        return {"result": False, "error": str(exc)}
    except Exception:
        return {"result": False, "error": "Cannot read database options; check access and catalog"}


def _same_target(before, current):
    return all(
        before["database"][key] == current["database"][key]
        for key in ("name", "database_id", "created", "version", "engine", "host", "instance")
    )


def manage(name, properties, instance_name="MSSQLSERVER", test=True, confirm=False):
    """Return a no-write plan or verified progress, including on partial failure.

    Apply requires test=False and confirm=True. Only existing local user databases
    are supported. Omitted properties are unmanaged. For auto_shrink and
    auto_close only boolean false is accepted. A non-empty plan requires
    an idle database and VIEW SERVER STATE (VIEW SERVER PERFORMANCE STATE on
    SQL Server 2022 and later). Use an exclusive maintenance window: activity
    checks do not reserve the database. Each ALTER commits separately; inspect
    the database after failure before retrying.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_database_options.manage name=Lab properties='{"maxdop":2}' instance_name=MSSQLSERVER test=True
    """
    status = _progress(test)
    changes = {}
    if type(test) is not bool or type(confirm) is not bool or (not test and not confirm):
        return {
            **status, "result": False,
            "changes": {},
            "error": "Apply requires test=False and confirm=True",
        }
    step = "preflight"
    try:
        _options.ident(name)
        with closing(connect(instance_name, __pillar__, 15, name)) as conn:
            conn.timeout = 30
            before = _options.snapshot(conn, name, instance_name)
            todo = _options.plan(before, properties)
            targets = _options.default_ids(before, properties)
            if test:
                if todo:
                    _options.require_idle(conn, before["database"])
                return {**_progress(test, "preview" if todo else "noop"),
                        "result": True, "changes": {key: diff for key, diff, _ in todo}}
            for index, (step, diff, sql) in enumerate(todo):
                params = _options.require_idle(conn, before["database"])
                current = _options.snapshot(conn, name, instance_name)
                if (
                    not _same_target(before, current)
                    or _options.default_ids(current, properties) != targets
                    or _options.plan(current, properties) != todo[index:]
                ):
                    raise _options.Refusal(f"Plan changed before {step}; inspect database options")
                status.update(phase="write", uncertain=True)
                _options.alter(conn, params, sql)
                status["phase"] = "verify"
                after = _options.snapshot(conn, name, instance_name)
                if not _same_target(before, after) or after["properties"][step] != diff["new"]:
                    raise _options.Refusal(
                        f"Readback mismatch after {step}; inspect database options"
                    )
                if step in targets:
                    observed = _options.default_ids(after, {step: diff["new"]})
                    if observed[step] != targets[step]:
                        raise _options.Refusal(f"Default target changed during {step}")
                changes[step] = diff
                status.update(phase="recheck", uncertain=False)
                if (
                    _options.default_ids(after, properties) != targets
                    or _options.plan(after, properties) != todo[index + 1 :]
                ):
                    raise _options.Refusal(f"Plan changed after {step}; inspect database options")
        return {**_progress(test, "complete" if changes else "noop"), "result": True, "changes": changes}
    except _options.Refusal as exc:
        return {**status, "result": False, "changes": changes, "error": str(exc)}
    except Exception:
        return {
            **status, "result": False,
            "changes": changes,
            "error": f"Database options failed at {step}; check permissions and verify current values",
        }
