"""Read-only local Report Server key lifecycle prerequisites. No key material or credentials."""

from saltext.mssql.utils import _rs_backup_scope
from saltext.mssql.utils import _rs_catalog_provider
from saltext.mssql.utils import _rs_retirement
from saltext.mssql.utils._platform import is_windows as _is_windows

__virtualname__ = "win_mssql_rs_keys"

_METHODS = {
    "backup": "BackupEncryptionKey",
    "rotate": "ReencryptSecureInformation",
    "restore": "RestoreEncryptionKey",
}

_CHECKS = {
    "backup": (
        "Require restricted ACLs and exclusive creation of a new protected backup",
        "Keep the password separate from the backup and outside Salt",
        "Prove restore in an isolated matching lab before relying on the backup",
    ),
    "rotate": (
        "Require explicit consent, exclusive maintenance and tested catalog and key backups",
        "Verify all scale-out members, plan reinitialization and test subscription delivery",
        "Back up the replacement key independently and rehearse recovery",
    ),
    "restore": (
        "Match the protected backup to the exact catalog and rehearse recovery in isolation",
        "Require explicit overwrite consent, a rollback point and exclusive maintenance",
        "Verify each node and test stored credentials and subscriptions after recovery",
    ),
}


def __virtual__():
    if not _is_windows():
        return False, "Report Server requires a Windows Minion"
    return __virtualname__


def plan(action, name="SSRS"):
    """
    Return local metadata and manual checks for backup, rotate or restore.

    This cannot establish key health, backup validity or permission to write.
    Removal of keys and encrypted information is always refused.

    No passwords or files are accepted and no provider method is invoked.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_keys.plan action=backup name=SSRS
    """
    if action == "remove_key":
        return _rs_catalog_provider.failure("Refusing deletion of a report server key registration")
    if action == "remove_encrypted_information":
        return _rs_catalog_provider.failure(
            "Refusing to delete protected data, subscription data and keys"
        )
    if not isinstance(action, str) or action not in _METHODS:
        return _rs_catalog_provider.failure("Select backup, rotate or restore")
    report = _rs_catalog_provider.inspect(name, _METHODS.values())
    if not report["result"]:
        return report
    state = report["catalog"]
    blockers = []
    if not state["database"]:
        blockers.append("No local catalog binding")
    elif state["logon_type"] != 2:
        blockers.append("Only service account bindings can be reviewed")
    if not state["initialized"]:
        blockers.append("Local initialization not confirmed")
    required = [_METHODS[action]]
    if action == "rotate":
        required.append(_METHODS["backup"])
    return _rs_catalog_provider.review(report, action, required, _CHECKS[action], blockers=blockers)


def assess_retirement(action, installation_id, name="SSRS"):
    """
    Assess remove_key or remove_encrypted_information without authorizing removal.

    Supply the independently inventoried local installation GUID, never a key.
    Only the read-only ListReportServersInDatabase method can be invoked. Returns
    result=False and empty changes even on a match: backup recovery and remaining
    access cannot be proved. Review blockers, missing methods and manual checks.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_keys.assess_retirement action=remove_key installation_id=10101010-aaaa-bbbb-cccc-111111111111 name=SSRS
    """
    return _rs_retirement.assess(action, installation_id, name)


def assess_backup(destination, installation_id, name="SSRS"):
    """
    Check one new local .snk destination and one independently identified installation.

    Return read-only prerequisite status and manual checks, not permission to export.
    Only ListReportServersInDatabase may be invoked. No media are opened or created.
    Use a non-sensitive path: Salt can retain job arguments. Never supply secrets.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_keys.assess_backup destination='C:\\Restricted\\new.snk' installation_id=10101010-aaaa-bbbb-cccc-111111111111 name=SSRS
    """
    return _rs_backup_scope.assess(destination, installation_id, name, _CHECKS["backup"])
