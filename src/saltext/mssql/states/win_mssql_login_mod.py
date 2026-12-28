"""Idempotent states for SQL Server logins."""
from __future__ import annotations

from saltext.mssql.utils import _security

__virtualname__ = "win_mssql_login"


def __virtual__():
    if "win_mssql_security.manage_principal" not in __salt__:
        return False, "The win_mssql_security execution module is not available"
    return __virtualname__


def present(name, settings={}, instance_name="MSSQLSERVER", password_profile=None):
    """Manage explicit fields only. Preview shows drift; repeats leave passwords alone.

    .. code-block:: yaml

        app:
          win_mssql_login.present:
            - settings:
                login_type: sql
                default_database: Lab
            - password_profile: app
    """
    return _security.state(__salt__, __opts__, name, "login", instance_name,
                           settings=settings, password_profile=password_profile)


def absent(name, instance_name="MSSQLSERVER", allow_drop=False):
    """Preview a guarded drop. Missing principals are a no-op.

    .. code-block:: yaml

        retired:
          win_mssql_login.absent:
            - allow_drop: true
    """
    return _security.state(__salt__, __opts__, name, "login", instance_name,
                           action="absent", allow_drop=allow_drop)


def enabled(name, instance_name="MSSQLSERVER"):
    """Preview the login status change; matching status is a no-op.

    .. code-block:: yaml

        app:
          win_mssql_login.enabled: []
    """
    return _security.state(__salt__, __opts__, name, "login", instance_name, action="enabled")


def disabled(name, instance_name="MSSQLSERVER"):
    """Preview the login status change; matching status is a no-op.

    .. code-block:: yaml

        app:
          win_mssql_login.disabled: []
    """
    return _security.state(__salt__, __opts__, name, "login", instance_name, action="disabled")
