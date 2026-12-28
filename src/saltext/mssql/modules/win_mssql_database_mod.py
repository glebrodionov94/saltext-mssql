"""Inspect and manage local SQL Server databases.

Create, alter and drop return name, result, changes and comment. Result is
True for success (including preview) or a no-op, and False on failure.
Inspect mode, phase and uncertain before retrying. Use test=True to preview without writes. Applying requires confirm=True.
"""

from builtins import list as _list

from saltext.mssql.utils import _database, _database_copy
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_database"


def __virtual__():
    if not is_windows():
        return False, "Database management requires a Windows Minion"
    return __virtualname__


def _lookup(provider, *args, **kwargs):
    try:
        reply = __salt__[provider](*args, **kwargs)
    except Exception:
        return {"result": False, "error": "Database lookup failed"}
    if isinstance(reply, dict):
        if reply.get("result") is False or "error" in reply:
            return {"result": False, "error": "Database lookup failed"}
        if not _database.same_scope(reply, kwargs["instance_name"], args[0] if args else None):
            return {"result": False, "error": "Database lookup scope mismatch"}
        if reply.get("result") is True:
            if provider == "win_mssql.database_list":
                if isinstance(reply.get("databases"), _list):
                    return reply
            elif type(reply.get("exists")) is bool:
                return reply
    return {"result": False, "error": "Incomplete database inventory"}


def _item(row, instance_name):
    details = row.copy()
    name = details.pop("name")
    settings = details.pop("settings")
    if not isinstance(name, str) or not name or not isinstance(settings, dict):
        raise ValueError
    return {"id": {"name": name}, "scope": {"instance_name": instance_name},
            "settings": settings, "state": details}


def list(instance_name="MSSQLSERVER", detailed=False, include_system=True, include_files=None,
        include_options=False, include_size=False, include_backup=False):
    """Return result and visible database items, or result=False on lookup failure.

    Set include_system=False to omit system databases. include_files overrides
    detailed. Options, allocated size and backup history are opt-in.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database.list instance_name=ERP detailed=True
    """
    reply = _lookup("win_mssql.database_list", instance_name=instance_name, detailed=detailed,
                   include_system=include_system, include_files=include_files,
                   include_options=include_options, include_size=include_size, include_backup=include_backup)
    if not reply["result"]:
        return reply
    try:
        items = [_item(row, instance_name) for row in reply["databases"]]
        if len({item["id"]["name"] for item in items}) != len(items):
            raise ValueError
        return {"result": True, "items": items}
    except (AttributeError, KeyError, TypeError, ValueError):
        return {"result": False, "error": "Incomplete database inventory"}


def info(name, instance_name="MSSQLSERVER", include_files=True,
        include_options=False, include_size=False, include_backup=False):
    """Return result, exists and item (null when absent), or result=False on failure.

    Reuse item.settings for present; collation is create-only.
    Set include_files=False to omit file details. Options, allocated size and
    backup history are opt-in.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database.info name=Sales instance_name=ERP
    """
    reply = _lookup(
        "win_mssql.database_info", name, instance_name=instance_name, include_files=include_files,
        include_options=include_options, include_size=include_size, include_backup=include_backup,
    )
    if not reply["result"]:
        return reply
    if not reply["exists"] and reply.get("database") is None and "files" not in reply:
        return {"result": True, "exists": False, "item": None}
    try:
        item = _item(reply["database"], instance_name)
        if not reply["exists"] or item["id"]["name"] != name:
            raise ValueError
        if include_files:
            if not isinstance(reply["files"], _list):
                raise ValueError
            item["state"]["files"] = reply["files"]
        return {"result": True, "exists": True, "item": item}
    except (AttributeError, KeyError, TypeError, ValueError):
        return {"result": False, "error": "Incomplete database inventory"}


def exists(name, instance_name="MSSQLSERVER"):
    """Return result and exists without files. A failed lookup returns result=False
    with no exists flag; only a successful lookup can report absence.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database.exists name=Sales instance_name=ERP
    """
    reply = info(name, instance_name=instance_name, include_files=False)
    if not reply["result"]:
        return reply
    return {"result": True, "name": name, "instance_name": instance_name, "exists": reply["exists"]}


def _manage(mode, name, instance_name, confirm, test, **options):
    if type(test) is not bool or type(confirm) is not bool:
        message = "test and confirm must be booleans"
    elif not test and not confirm:
        message = "Set confirm=True to apply or test=True to preview"
    elif mode == "drop" and options.get("allow_drop") is not True:
        message = "Dropping a database requires allow_drop=True even in preview"
    else:
        return _database.reconcile(
            __salt__, name, mode=mode, instance_name=instance_name, test=test, **options
        )
    return _database.failure(dict(_database.progress(test), name=name), message)


def create(
    name, instance_name="MSSQLSERVER", settings={}, confirm=False, test=False,
):
    """Create a missing database. Refuse drift on an existing database rather
    than altering it. Omitted properties use server defaults.

    Return name, result, changes and comment. Preview returns result=True,
    a plan for drift and empty changes. Applying requires confirm=True. Check for partial changes
    if result=False; a successful no-op returns True with empty changes.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database.create name=Sales instance_name=ERP settings='{"recovery_model":"FULL"}' test=True
    """
    return _manage(
        "create", name, instance_name, confirm, test, settings=settings,
    )


def alter(
    name, instance_name="MSSQLSERVER", settings={}, confirm=False, test=False,
):
    """Change only requested properties on an existing database. Refuse a
    missing database or an in-place collation change.

    Return name, result, changes and comment. Preview returns result=True,
    a plan for drift and empty changes. Applying requires confirm=True. Check for partial changes
    if result=False; a successful no-op returns True with empty changes.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database.alter name=Sales instance_name=ERP settings='{"compatibility_level":150}' test=True
    """
    return _manage(
        "alter", name, instance_name, confirm, test, settings=settings,
    )


def drop(name, instance_name="MSSQLSERVER", allow_drop=False, confirm=False, test=False):
    """Drop a database only with allow_drop=True and confirm=True.

    Even a preview requires allow_drop=True. Return name, result, changes and
    comment: True for planned removal with test=True, success or
    confirmed absence, False on failure. Removal destroys the database.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database.drop name=Sales instance_name=ERP allow_drop=True test=True
    """
    return _manage("drop", name, instance_name, confirm, test, allow_drop=allow_drop)


def copy(source, destination, instance_name="MSSQLSERVER", data_directory=None,
         log_directory=None, overwrite=False, timeout=3600, confirm=False, test=False):
    """Create an independent writable copy on the same standalone instance.

    Use a new database name. Overwrite is reserved and must be False.
    Preview checks catalog and paths only. Applying requires confirm=True,
    sysadmin and private local directories accessible to SQL Server and Salt.
    A failed attempt can leave temporary media or a restoring database.
    Inspect phase and temporary_file before retrying. Never run on every highstate.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_database.copy Sales SalesTest test=True
    """
    return _database_copy.run(__pillar__, source, destination, instance_name,
                              data_directory, log_directory, overwrite, timeout, confirm, test)
