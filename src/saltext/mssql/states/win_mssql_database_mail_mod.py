"""Manage a Database Mail account, profile and association."""

from saltext.mssql.utils._instance_state import apply as _apply

__virtualname__ = "win_mssql_database_mail"
_FUNCTION = "win_mssql_database_mail.manage"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def managed(
    name, profile_name, email_address, mail_server_name, instance_name="MSSQLSERVER",
    display_name=None, reply_to_address=None, description=None, tcp_port=None,
    use_default_credentials=None, enable_ssl=None, logging_level=None,
):
    """
    Manage a mail account and its private profile without sending mail.

    Test mode previews changes. A matching pair returns success with no changes.
    Stored SMTP users, granted profiles and shared accounts are not modified.

    .. code-block:: yaml

        Ops:
          win_mssql_database_mail.managed:
            - profile_name: Alerts
            - email_address: ops@example.org
            - mail_server_name: smtp.example.org
            - enable_ssl: true
    """
    return _apply(
        name, __salt__[_FUNCTION], __opts__, name=name, profile_name=profile_name,
        email_address=email_address, mail_server_name=mail_server_name, instance_name=instance_name,
        display_name=display_name, reply_to_address=reply_to_address, description=description,
        tcp_port=tcp_port, use_default_credentials=use_default_credentials, enable_ssl=enable_ssl,
        logging_level=logging_level,
    )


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
        name, __salt__[_FUNCTION], __opts__, name=name, profile_name=profile_name,
        instance_name=instance_name, ensure="absent", allow_drop=allow_drop,
    )
