"""Local SQL Server options for existing disabled FILE audits."""

from contextlib import closing

from saltext.mssql.utils import _audit_options as _options
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_audit_options"


def __virtual__():
    if not is_windows():
        return False, "SQL Audit requires Windows"
    return __virtualname__


def info(name, instance_name="MSSQLSERVER"):
    """
    Return options and GUID of one supported disabled local FILE audit.
    Missing or unsupported resources return result=False, not default options.
    Pass settings with name and GUID to manage. Zero limits are read-only.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_audit_options.info name=Trail instance_name=MSSQLSERVER
    """
    try:
        with closing(connect(instance_name, __pillar__, 15, "master")) as conn:
            options = _options.read(conn, name)
            keys = ("queue_delay", "max_size_mb", "max_rollover_files", "filter_event_id")
            settings = {key: options[key] for key in keys if options[key] not in (0, None)}
            return dict(result=True, options=options, settings=settings)
    except _options.Refusal as exc:
        return dict(result=False, error=str(exc))
    except Exception:
        return dict(result=False, error="Audit options unavailable")


def manage(name, guid, instance_name="MSSQLSERVER", queue_delay=None,
           max_size_mb=None, max_rollover_files=None, on_failure=None,
           filter_event_id=None, remove_filter=False, allow_change=False, test=False, confirm=False):
    """
    Return an option delta for a disabled FILE audit pinned by exact name and GUID.
    Preview with test=True. Changes require allow_change=True; confirm=True
    executes immediately outside preview. No implicit audit creation or activation.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_audit_options.manage name=Trail guid=dae45032-9914-43aa-839f-f4a6d051baff queue_delay=2000 allow_change=True test=True
    """
    outcome = None
    try:
        if any(type(flag) is not bool for flag in (test, confirm, allow_change)) or not (test or confirm):
            raise _options.Refusal("Use test=True or confirm=True")
        desired = _options.validate(name, guid, queue_delay, max_size_mb,
                                    max_rollover_files, on_failure, filter_event_id,
                                    remove_filter)
        with closing(connect(instance_name, __pillar__, 15, "master")) as conn:
            outcome = _options.reconcile(conn, name, guid, desired, allow_change, test)
        if "progress" in outcome:
            outcome["progress"]["identity"]["instance_name"] = instance_name
        return outcome
    except _options.Refusal as exc:
        return dict(result=False, error=str(exc), error_code="preflight_failed")
    except Exception:
        if outcome and not test:
            return dict(result=False, changes=outcome["changes"],
                        progress=outcome.get("progress"), error_code="close_failed",
                        error=outcome.get("error", "Audit connection close failed; inspect before retrying"))
        return dict(result=False, error="Audit options unavailable; inspect before retrying")
