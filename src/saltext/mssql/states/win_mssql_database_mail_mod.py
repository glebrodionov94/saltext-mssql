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
    username=None, password=None, update_password=False,
    public_profile=None, default_profile=None, account_description=None, profile_description=None,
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
            - email_address: ops@example.org
            - mail_server_name: smtp.example.org
            - enable_ssl: true
    """
    return _apply(
        name, __salt__[_FUNCTION], __opts__, name=name, profile_name=profile_name,
        email_address=email_address, mail_server_name=mail_server_name, instance_name=instance_name,
        display_name=display_name, reply_to_address=reply_to_address, description=description,
        tcp_port=tcp_port, use_default_credentials=use_default_credentials, enable_ssl=enable_ssl,
        account_description=account_description, profile_description=profile_description,
        logging_level=logging_level, username=username, password=password,
        update_password=update_password, public_profile=public_profile, default_profile=default_profile,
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
