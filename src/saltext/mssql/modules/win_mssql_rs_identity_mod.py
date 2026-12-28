"""Local report server identity, guarded unattended removal and SMTP previews."""

from saltext.mssql.utils import _rs_identity
from saltext.mssql.utils import _rs_web_provider
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_rs_identity"
__load__ = ["info", "plan", "plan_unattended_removal", "remove_unattended_account"]


def __virtual__():
    if not is_windows():
        return False, "Reporting Services requires a Windows Minion"
    return __virtualname__


def info(name="SSRS"):
    """Return local service and unattended account names, SMTP mode, server and sender.

    Pass nonempty settings to plan for a read-only comparison. Disabled SMTP
    and divergent service accounts are excluded. Never retrieve authentication
    secrets or test mail delivery. A failed or
    unsupported WMI read returns result=False, not an empty configuration.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_identity.info name=SSRS
    """
    try:
        return {"result": True, **_rs_identity.inventory(name)}
    except Exception as exc:
        return _rs_web_provider.failure(exc)


def plan(
    name, service_account=None, unattended_account=None, smtp_server=None, sender_email_address=None
):
    r"""Compare only named identities or the SMTP host and sender pair without writing.

    Return result=None on metadata drift, True on a match or False on refusal.
    Omitted fields are unmanaged. Never supply passwords or connection strings.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_identity.plan name=SSRS service_account='LAB\Reports'
        salt-call --local win_mssql_rs_identity.plan name=SSRS smtp_server=mail.example.org sender_email_address=reports@example.org
    """
    try:
        return _rs_identity.plan(
            name, service_account, unattended_account, smtp_server, sender_email_address
        )
    except Exception as exc:
        return _rs_web_provider.failure(exc)


def plan_unattended_removal(name, expected_account, allow_remove=False):
    r"""Preview removal only for a matching unattended account and allow_remove=True.

    Return result=None for drift, True for an empty account or False on refusal.
    Require the same initialized installation and method as removal preview.
    No account, password or service is changed.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_identity.plan_unattended_removal name=SSRS expected_account='LAB\Reader' allow_remove=True
    """
    try:
        return _rs_identity.removal(name, expected_account, allow_remove)
    except Exception as exc:
        return _rs_web_provider.failure(exc)


def remove_unattended_account(
    name, expected_account, allow_remove=False, confirm=False, test=False
):
    r"""Remove only the expected local unattended entry, never the Windows user.

    Require allow_remove=True and, outside preview, confirm=True. Return None
    in result for planned drift, True on verified removal or absence and False
    on refusal or uncertain outcome. Inspect before retrying a failed write.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_identity.remove_unattended_account name=SSRS expected_account='LAB\Reader' allow_remove=True test=True
    """
    try:
        return _rs_identity.remove(name, expected_account, allow_remove, confirm, test)
    except Exception as exc:
        return _rs_web_provider.failure(exc)
