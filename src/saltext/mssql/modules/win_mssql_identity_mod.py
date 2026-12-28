"""Local SQL Server advanced identity checks, independent of login creation."""

import contextlib

from saltext.mssql.utils import _operation
from saltext.mssql.utils import _connection, _identity, _security
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_identity"


def __virtual__():
    if not is_windows():
        return False, "win_mssql_identity requires a Windows Minion"
    return __virtualname__


def _call(operation, instance, database, **kwargs):
    try:
        if database is not None:
            _security.ident(database)
        session = _connection.connect(instance, __pillar__, 5, database or "master")
        with contextlib.closing(session) as conn:
            conn.timeout = 15
            return operation(conn, database, **kwargs)
    except _security.Refusal as exc:
        return {"result": False, "error": str(exc)}
    except Exception:
        return {"result": False, "error": "Identity operation failed; verify access and catalog state"}


def principal_info(name, database=None, expected_type=None, expected_sid=None,
                   expected_source=None, expected_language=None, instance_name="MSSQLSERVER"):
    """Return exists and item with login or database user metadata. Read only.

    Return result=False on invisible, ambiguous or mismatched identities.
    Use expected_source for a certificate or asymmetric key name, not key data.

    CLI Example:

    .. code-block:: bash

        salt-call win_mssql_identity.principal_info name=Signer database=Lab expected_type=certificate expected_source=Signing
    """
    return _call(_identity.inspect_principal, instance_name, database, instance_name=instance_name, name=name,
                 expected_type=expected_type, expected_sid=expected_sid,
                 expected_source=expected_source, expected_language=expected_language)


def impersonation_info(name=None, database=None, instance_name="MSSQLSERVER"):
    """Check the current caller's effective permission without changing context.

    Return scope and allowed (boolean) on success. A denied permission is
    allowed=False; an unknown permission returns result=False. Omit name for
    IMPERSONATE ANY LOGIN, or specify an individual login or database user.

    CLI Example:

    .. code-block:: bash

        salt-call win_mssql_identity.impersonation_info name=reader database=Lab
    """
    return _call(_identity.impersonation, instance_name, database, name=name)


def manage_language(name, language, expected_sid, instance_name="MSSQLSERVER",
                    test=True, confirm=False):
    """Plan or verify the default language of an existing SID-pinned SQL login.

    Return status, preview plan or verified changes. Preview by default; no changes on repeat.
    Applying requires test=False and confirm=True. No identity replacement.
    Use a quoted hexadecimal SID string from a trusted inventory.

    CLI Example:

    .. code-block:: bash

        salt-call win_mssql_identity.manage_language name=app language=Deutsch expected_sid='"0x00112233445566778899AABBCCDDEEFF"' test=True
    """
    progress = {"stage": "validate"}
    try:
        _identity.validate_language(name, language, expected_sid, test, confirm)
        progress["stage"] = "read"
        session = _connection.connect(instance_name, __pillar__, 5, "master")
        with contextlib.closing(session) as conn:
            conn.timeout = 15
            return _identity.manage_language(conn, name, language, expected_sid, test, progress)
    except Exception as exc:
        message = str(exc) if isinstance(exc, _security.Refusal) else "Identity operation failed; verify access and catalog state"
        stage = progress["stage"]
        if stage == "cleanup":
            return _operation.outcome("partial", message, progress["confirmed"], stage=stage, code="cleanup_failed")
        if stage in ("write", "readback"):
            return _operation.outcome("uncertain", message, stage=stage)
        return _operation.outcome("failed", message, stage=stage,
                                  code="invalid_argument" if stage == "validate" else "read_failed")
