"""Manage a Database Mail account, profile and association."""

from saltext.mssql.utils import _operation

__virtualname__ = "win_mssql_database_mail"
_FUNCTION = "win_mssql_database_mail.manage"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def _apply(label, **kwargs):
    test = __opts__.get("test", False)
    try:
        if type(test) is not bool:
            raise ValueError
        reply = __salt__[_FUNCTION](test=test, confirm=not test, **kwargs)
    except Exception:
        reply = _operation.outcome("failed", "Operation failed; inspect before retrying")
    return _operation.state(label, reply, test)


def managed(
    name, profile_name, settings, instance_name="MSSQLSERVER",
    username=None, password=None, update_password=False,
):
    """
    Manage a mail account and profile without sending mail.

    Test mode previews changes. A matching pair returns success with no changes.
    For SMTP authentication supply username and password together over SSL.
    Set update_password=True only for deliberate rotation, then reset it.
    Use account_description and profile_description independently, or description
    for both. Rotation reports planned or submitted, never password equality.

    Public access requires public_profile=True; default_profile=True never
    replaces another public default. Shared pairs cannot opt in.

    .. code-block:: yaml

        Ops:
          win_mssql_database_mail.managed:
            - profile_name: Alerts
            - settings:
                email_address: ops@example.org
                mail_server_name: smtp.example.org
                enable_ssl: true
    """
    return _apply(name, name=name, profile_name=profile_name, settings=settings,
                  instance_name=instance_name, username=username, password=password,
                  update_password=update_password)


def absent(name, profile_name, instance_name="MSSQLSERVER", allow_drop=False):
    """
    Remove only a dedicated, linked account and profile without principal grants.

    Even previews require explicit consent. Two absent objects return success
    with no changes. A surviving unlinked object requires manual inspection.

    .. code-block:: yaml

        Ops:
          win_mssql_database_mail.absent:
            - profile_name: Alerts
            - allow_drop: true
    """
    return _apply(
        name, name=name, profile_name=profile_name,
        instance_name=instance_name, ensure="absent", allow_drop=allow_drop,
    )
