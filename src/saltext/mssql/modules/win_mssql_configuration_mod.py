"""SQL Server configuration options, memory, and MAXDOP management."""
from __future__ import annotations

from contextlib import contextmanager as _contextmanager

from saltext.mssql.utils import _operation
from saltext.mssql.utils import _configuration as _config
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows
from saltext.mssql.utils._sql import execute_query

__virtualname__ = "win_mssql_configuration"


def __virtual__():
    if not is_windows():
        return False, "win_mssql_configuration is supported only on Windows Minions"
    return __virtualname__


_CATALOG_SQL = """
    SELECT name, CONVERT(bigint, value) AS value,
           CONVERT(bigint, value_in_use) AS value_in_use,
           CONVERT(bigint, minimum) AS minimum,
           CONVERT(bigint, maximum) AS maximum,
           is_dynamic, is_advanced
    FROM sys.configurations ORDER BY name
"""


def options(instance_name="MSSQLSERVER"):
    """Return all SQL Server configuration options and their effective values.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_configuration.options
    """
    snapshot = _options(instance_name)
    try:
        rows = _config.catalog(snapshot["options"])
        return {"result": True, "items": [_config.item(row, instance_name) for row in rows.values()]}
    except Exception:
        return {"result": False, "error": _config.READ_ERROR}


def _options(instance_name):
    try:
        conn = connect(instance_name, __pillar__, 5, "master")
        try:
            rows = execute_query(conn, _CATALOG_SQL)["rows"]
        finally:
            conn.close()
        return {"result": True, "options": rows}
    except Exception:
        return {"result": False, "error": _config.READ_ERROR}


def _snapshot(conn, name):
    # Compare in Python just like settings/diff; SQL collation may be case-sensitive.
    rows = _config.catalog(execute_query(conn, _CATALOG_SQL)["rows"])
    option = rows.pop(name.casefold(), None)
    pending = {r["name"]: (r["value"], r["value_in_use"]) for r in rows.values()
               if _config.pending_change(r)}
    return {"result": True, "exists": option is not None, "option": option,
            "pending_options": pending}


def option_info(name, instance_name="MSSQLSERVER"):
    """Return an option, its reusable settings mapping when representable,
    under item.settings, and unrelated configured/active pairs in pending_options.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_configuration.option_info name='remote access'
    """
    snapshot = _read_option(name, instance_name)
    if snapshot["result"]:
        row = snapshot.pop("option")
        snapshot["item"] = _config.item(row, instance_name) if row else None
    return snapshot


def _read_option(name, instance_name):
    try:
        if not isinstance(name, str) or not name.strip():
            raise _config.Refusal(_config.READ_ERROR)
        conn = connect(instance_name, __pillar__, 5, "master")
        try:
            return _snapshot(conn, name)
        finally:
            conn.close()
    except Exception:
        return {"result": False, "error": _config.READ_ERROR}


def _guard(conn, name, allowed):
    try:
        info = _snapshot(conn, name)
    except Exception:
        raise _config.Refusal(_config.READ_ERROR) from None
    if not info["exists"]:
        raise _config.Refusal(f"Cannot verify configuration option {name!r}")
    conflicts = [key for key, pair in info["pending_options"].items()
                 if allowed.get(key) != pair]
    if conflicts:
        raise _config.Refusal("Pending SQL Server options: " + ", ".join(conflicts))
    return info["option"]


def _execute(conn, statement, params=None):
    try:
        _drain(conn, statement, params)
    except Exception:
        stage = "sp_configure" if params else "RECONFIGURE"
        raise _config.Refusal(f"{stage} failed; inspect before retrying") from None


def _drain(conn, statement, params):
    cursor = conn.cursor()
    try:
        if params is None:
            cursor.execute(statement)
        else:
            cursor.execute(statement, params)
        # pyodbc can surface a refusal only when advancing to the next result.
        while cursor.nextset():
            pass
    finally:
        cursor.close()


def _configure(conn, name, value, allowed):
    _execute(conn, "EXEC sys.sp_configure ?, ?", (name, value))
    # sp_configure stages a value; RECONFIGURE applies *all* staged options.
    staged = _guard(conn, name, allowed)
    if staged["value"] != value:
        raise _config.Refusal(f"Unexpected pending value for {name}")
    _execute(conn, "RECONFIGURE")


@_contextmanager
def _write_connection(instance):
    try:
        conn = connect(instance, __pillar__, 15, "master")
    except Exception:
        raise _config.Refusal("Cannot open SQL Server configuration connection") from None
    try:
        yield conn
    finally:
        try:
            conn.close()
        except Exception:
            raise _config.Refusal("Cannot close SQL Server configuration connection") from None


class _BeforeWrite(_config.Refusal):
    """The target could not be verified and no sp_configure was attempted."""


def _write(instance, option, value):
    name = option["name"]
    attempted = False
    try:
        with _write_connection(instance) as conn:
            current = _guard(conn, name, {})
            if any(current[key] != option[key] for key in ("value", "value_in_use")):
                raise _config.Refusal(f"Configuration option {name} changed before write")
            attempted = True
            _configure(conn, name, value, {})
    except _config.Refusal as exc:
        if attempted:
            raise
        raise _BeforeWrite(str(exc)) from None


def _diagnostic(exc):
    return str(exc) if isinstance(exc, _config.Refusal) else "Unexpected configuration failure"


def _restore(instance, allowed):
    errors = []
    try:
        # A previous cursor may have failed after committing. Reconnect and
        # distinguish a refused enable from an inactive but staged enable.
        with _write_connection(instance) as conn:
            row = _guard(conn, _config.FLAG, allowed)
            pair = (row["value"], row["value_in_use"])
            if pair in ((1, 0), (1, 1)):
                _configure(conn, row["name"], 0, allowed)
            elif pair != (0, 0):
                raise _config.Refusal("Unexpected show advanced options during cleanup")
    except Exception as exc:
        errors.append(f"Restore failed: {_diagnostic(exc)}")
    try:
        if _config.advanced_value(instance, _read_option) != 0:
            errors.append("show advanced options is still enabled")
            return errors, True
    except Exception as exc:
        errors.append(f"Cannot verify show advanced options: {_diagnostic(exc)}")
        return errors, True
    return errors, False


def _verify(state, numeric):
    if state["value"] != numeric or (state["is_dynamic"] and _config.pending_change(state)):
        raise _config.Refusal(f"Cannot verify requested value for {state['name']}")


def set_option(name, value, instance_name="MSSQLSERVER", confirm=False, test=False):
    """Plan or apply a numeric option and verify the configured value.

    Use test=True for a plan or literal confirm=True under exclusive access.
    Return configured and active values, changes and pending_restart on success.
    Unrelated pending options block RECONFIGURE. Inspect the target after a
    failure before retrying; cleanup only concerns the temporary advanced flag.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_configuration.set_option name='remote access' value=1 test=True
    """
    try:
        _config.guard(instance_name, test, confirm)
        value = _config.integer(value)
    except _config.Refusal as exc:
        return _operation.outcome("failed", str(exc), stage="validate", code="invalid_request")
    errors = []
    cleanup = []
    allowed = {}
    attempted = manual = temporary = False
    try:
        option, numeric, changes, enable = _config.read_plan(
            name, value, instance_name, _read_option
        )
        name = option["name"]
        state = option
        if test and changes:
            pending = not option["is_dynamic"] and option["value_in_use"] != numeric
            return _operation.outcome("planned", _notice("SQL Server option would be updated", pending, instance_name),
                                      changes, name=name, activation=_activation([name] if pending else [], True))
        if changes:
            if enable:
                with _write_connection(instance_name) as conn:
                    flag = _guard(conn, _config.FLAG, {})
                    if (flag["value"], flag["value_in_use"]) != (0, 0):
                        raise _config.Refusal("show advanced options changed before enable")
                    # Arm only after preflight but before the first possible commit.
                    attempted = temporary = True
                    _configure(conn, flag["name"], 1, {})
                if _config.advanced_value(instance_name, _read_option) != 1:
                    raise _config.Refusal("Cannot verify temporary show advanced options")
            attempted = True
            _write(instance_name, option, numeric)
            state = _config.read(name, instance_name, _read_option)
            # Only a successfully reconfigured static target can legitimately
            # remain pending while we switch the temporary flag back off.
            if not state["is_dynamic"] and state["value"] == numeric:
                allowed[state["name"]] = (numeric, state["value_in_use"])
        _verify(state, numeric)
    except Exception as exc:
        if isinstance(exc, _BeforeWrite):
            attempted = temporary
        errors.append(f"Configuration failed: {_diagnostic(exc)}")
    finally:
        if temporary:
            cleanup, manual = _restore(instance_name, allowed)
    if temporary and not errors:
        try:
            state = _config.read(name, instance_name, _read_option)
            _verify(state, numeric)
        except Exception as exc:
            errors.append(f"Final configuration verification failed: {_diagnostic(exc)}")
    if errors or cleanup:
        message = "; ".join(errors + cleanup)
        if manual:
            message += "; manual intervention required: inspect show advanced options"
        metadata = dict(cleanup_error="; ".join(cleanup) or None, manual_intervention_required=manual)
        if errors:
            return _operation.outcome("uncertain" if attempted else "failed", message,
                                      stage="write_or_verify" if attempted else "preflight",
                                      code="configuration_failed", **metadata)
        status = "partial"
        metadata.update(code="restore_failed", stage="cleanup")
    else:
        metadata = {}
        status = "applied" if changes else "noop"
        message = "Verified SQL Server option" if changes else "SQL Server option is already configured"
    pending = not state["is_dynamic"] and state["value"] != state["value_in_use"]
    return _operation.outcome(status, _notice(message, pending, instance_name), changes,
                              name=name, value=state["value"], value_in_use=state["value_in_use"],
                              is_dynamic=state["is_dynamic"], pending_restart=pending,
                              activation=_activation([name] if pending else [], False), **metadata)


def _notice(message, pending, instance):
    return message + (f"; restart required for SQL Server instance {instance!r}" if pending else "")


def _activation(names, preview):
    return {"phase": "planned" if preview else "observed", "pending_restart": names}


def pending(instance_name="MSSQLSERVER"):
    """List configured and active values that differ in one sys.configurations read.

    Return option names mapped to value and value_in_use under pending_restart
    (static options) or pending_dynamic (inspect before reconfiguring). Known
    effective memory defaults are omitted. The unknown group contains options
    with unavailable values or an undetermined activation mode. Requires read
    access to sys.configurations in master. Failed, empty or malformed reads
    return result=False. No settings or services are changed.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_configuration.pending instance_name=MSSQLSERVER
    """
    failure = {"result": False, "error": _config.READ_ERROR}
    snapshot = _options(instance_name)
    if snapshot.get("result") is not True or not snapshot.get("options"):
        return failure

    result = {"result": True, "pending_restart": {}, "pending_dynamic": {}, "unknown": {}}
    seen = set()
    required = {"name", "value", "value_in_use", "is_dynamic"}
    for row in snapshot["options"]:
        if not isinstance(row, dict) or not required.issubset(row):
            return failure
        name = row["name"]
        if not isinstance(name, str) or not name.strip() or name.casefold() in seen:
            return failure
        seen.add(name.casefold())
        values = {key: row[key] for key in ("value", "value_in_use")}
        if any(v is not None and type(v) is not int for v in values.values()):
            return failure
        dynamic = row["is_dynamic"]
        if None in values.values() or type(dynamic) not in (int, bool) or dynamic not in (0, 1):
            group = "unknown"
        elif not _config.pending_change(row):
            continue
        else:
            group = "pending_dynamic" if dynamic else "pending_restart"
        result[group][name] = values
    return result


def diff(options, instance_name="MSSQLSERVER"):
    """Compare a nonempty mapping of option names to integers without making changes.

    Requires read access to sys.configurations. Names are case-insensitive;
    signed decimal strings are accepted. Invalid requests and unavailable
    metadata return result=False, not a compliance verdict.

    On success, compliant means both configured and active values match,
    allowing SQL Server's effective memory defaults for a configured zero.
    Differences use catalog names. Counts for configured and active measure
    mismatches. Pending counts reflect existing differences between configured
    and active values; pending_restart counts only non-dynamic ones. All counts
    cover only the requested options.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_configuration.diff options='{"max degree of parallelism": 4}'
    """
    import re
    from collections.abc import Mapping

    if not isinstance(options, Mapping) or not options:
        return {"result": False, "error": "Expected a nonempty mapping of configuration options"}
    requested = {}
    for name, value in options.items():
        if not isinstance(name, str) or not name.strip() or name.casefold() in requested:
            return {"result": False, "error": "Expected unique nonblank configuration names"}
        if type(value) is not int and not (
            isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]+", value)
        ):
            return {"result": False, "error": "SQL Server configuration requires an integer"}
        requested[name.casefold()] = value

    snapshot = _options(instance_name)
    failure = {"result": False, "error": _config.READ_ERROR}
    if snapshot.get("result") is not True or not snapshot.get("options"):
        return failure
    try:
        rows = _config.catalog(snapshot["options"])
    except Exception:
        return failure
    catalog = {key: row for key, row in rows.items() if key in requested}
    if requested.keys() != catalog.keys():
        return {"result": False, "error": "Unknown or inaccessible SQL Server configuration option"}

    differences = {}
    counts = {"checked": len(requested), "different": 0, "configured": 0, "active": 0,
              "pending": 0, "pending_restart": 0}
    for key, row in catalog.items():
        try:
            desired = _config.validate_value(row, requested[key])
        except ValueError:
            return {"result": False, "error": f"Invalid configuration value for {row['name']}"}
        pending = _config.pending_change(row)
        restart = pending and not row["is_dynamic"]
        configured_matches = row["value"] == desired
        active_matches = row["value_in_use"] == desired or (configured_matches and not pending)
        if configured_matches and active_matches:
            continue
        differences[row["name"]] = {
            "desired": desired, "configured": row["value"], "active": row["value_in_use"],
            "configured_matches": configured_matches, "active_matches": active_matches,
            "pending": pending, "pending_restart": restart,
        }
        counts["different"] += 1
        counts["configured"] += not configured_matches
        counts["active"] += not active_matches
        counts["pending"] += pending
        counts["pending_restart"] += restart
    return {"result": True, "compliant": not differences, "counts": counts,
            "differences": differences}

_MIN = "min server memory (mb)"
_MAX = "max server memory (mb)"


def _catalog(instance):
    try:
        snapshot = _options(instance_name=instance)
        if snapshot["result"] is not True or not snapshot["options"]:
            raise _config.Refusal
        return _config.catalog(snapshot["options"])
    except Exception:
        raise _config.Refusal(_config.READ_ERROR) from None


def _plan_settings(rows, options, instance):
    def reader(name, _instance):
        return {"result": True, "exists": True, "option": rows[name.casefold()]}

    pending = {key: row["name"] for key, row in rows.items() if _config.pending_change(row)}
    desired = {}
    changes = {}
    restart = []
    for name, value in options.items():
        if not isinstance(name, str) or not name.strip() or name.casefold() in desired:
            raise _config.Refusal("Expected unique nonblank configuration names")
        key = name.casefold()
        if key not in rows:
            raise _config.Refusal("Unknown SQL Server configuration option")
        row = rows[key]
        other = [label for k, label in pending.items() if k != key]
        desired[key], delta, _ = _config.plan(
            dict(row, pending_options=other), value, reader, instance
        )
        if delta:
            changes[key] = delta
        if not row["is_dynamic"] and row["value_in_use"] != desired[key]:
            restart.append(key)
    if len(restart) > 1 and changes:
        raise _config.Refusal("Apply only one restart-requiring change at a time")
    if _MIN in desired or _MAX in desired:
        for bound in (_MIN, _MAX):
            row = rows.get(bound)
            if not row or not row["is_dynamic"] or not row["is_advanced"] or _config.pending_change(row):
                raise _config.Refusal("Invalid or inactive SQL Server memory setting")
            if bound != _MAX or row["value"] != 0:
                _config.validate_value(row, row["value"])
        current_max = rows[_MAX]["value_in_use"]
        low = desired.get(_MIN, rows[_MIN]["value"])
        high = desired.get(_MAX, current_max)
        if high <= 0 or low > high:
            raise _config.Refusal("Invalid minimum and maximum SQL Server memory bounds")
        # Do not let an intermediate minimum exceed the previous maximum.
        first = _MAX if low > current_max else _MIN
        if first in changes:
            changes = {first: changes[first], **changes}
    # A new static discrepancy would block every subsequent RECONFIGURE.
    if changes and restart:
        key = restart[0]
        changes[key] = changes.pop(key)
    return desired, changes, restart


def settings(options, instance_name="MSSQLSERVER", confirm=False, test=False):
    """Plan or apply a nonempty option map, preserving omitted options.

    Use exclusive access. Writes are separate; failures retain verified progress.
    Activation lists static restart requirements, not a restart command.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_configuration.settings options='{"remote access": 1}' test=True
    """
    delta = {}
    fields = {}
    stage = "validate"
    try:
        _config.guard(instance_name, test, confirm)
        if not isinstance(options, dict) or not options:
            raise _config.Refusal("Expected a nonempty dictionary of configuration options")
        seen = set()
        for name, value in options.items():
            if not isinstance(name, str) or not name.strip() or name.casefold() in seen:
                raise _config.Refusal("Expected unique nonblank configuration names")
            seen.add(name.casefold())
            _config.integer(value)
        stage = "preflight"
        rows = _catalog(instance_name)
        desired, changes, restart = _plan_settings(rows, options, instance_name)
        for key, proposed in changes.items():
            label = rows[key]["name"]
            if test:
                receipt = proposed
            else:
                stage = "apply"
                reply = set_option(label, desired[key], instance_name=instance_name, confirm=True)
                receipt = _config.verified_delta(reply, label, desired[key])
            if receipt:
                field, = receipt
                fields[label] = field
                delta[label] = receipt[field]
            if not test and reply.get("result") is not True:
                status = "uncertain" if reply.get("status") == "uncertain" else ("partial" if delta else "failed")
                pending = reply.get("pending_restart") is True
                return _operation.outcome(
                    status, _notice(f"Cannot update SQL Server option {label!r}; inspect before retrying",
                                    pending, instance_name), delta, code="option_failed", stage=stage,
                    changed_fields=fields, manual_intervention_required=reply.get("manual_intervention_required") is True,
                    activation=_activation([label] if pending else [], False),
                )
        if changes and not test:
            stage = "readback"
            actual = _catalog(instance_name)
            _, outstanding, restart = _plan_settings(actual, desired, instance_name)
            if outstanding or any(actual[k]["is_dynamic"] != rows[k]["is_dynamic"] for k in desired):
                raise _config.Refusal("Cannot verify SQL Server settings after update")
        status = ("planned" if test else "applied") if delta else "noop"
        message = "SQL Server settings would be updated" if status == "planned" else "Verified SQL Server settings"
        return _operation.outcome(status, _notice(message, restart, instance_name), delta, changed_fields=fields,
                                  activation=_activation([rows[k]["name"] for k in restart], status == "planned"))
    except Exception as exc:
        status = "uncertain" if stage in ("apply", "readback") else "failed"
        return _operation.outcome(status, _diagnostic(exc), delta if not test else {},
                                  code="settings_failed", stage=stage, changed_fields=fields)
