"""Idempotent states for SQL Server server-role membership."""
from __future__ import annotations

from saltext.mssql.utils import _security

__virtualname__ = "win_mssql_role"


def __virtual__():
    if "win_mssql_security.manage_principal" not in __salt__:
        return False, "The win_mssql_security execution module is not available"
    return __virtualname__


def present(name, owner=None, instance_name="MSSQLSERVER", members=None,
            remove_members=None, allow_remove=False, exact=False):
    """Manage owner and named direct members. Preview lists drift; repeats are no-ops.

    By default, unlisted members are unchanged. For user-defined roles only,
    set ``exact=True`` with an explicit ``members`` list and omit ``remove_members``.
    Removing extra direct members requires ``allow_remove=True``; with this
    consent an empty list clears all direct members.

    .. code-block:: yaml

        team:
          win_mssql_role.present:
            - members: [app]
    """
    return _security.state(__salt__, __opts__, name, "server_role", instance_name,
                           owner=owner, members=members, remove_members=remove_members,
                           allow_remove=allow_remove, exact=exact)


def member_present(name, member, instance_name="MSSQLSERVER"):
    """Preview a single direct edge; do nothing if it already matches.

    .. code-block:: yaml

        team:
          win_mssql_role.member_present:
            - member: app
    """
    return _security.state(__salt__, __opts__, name, "server_role", instance_name,
                           membership_only=True, members=[member])


def member_absent(name, member, instance_name="MSSQLSERVER", allow_remove=False):
    """Preview a single direct edge; do nothing if it already matches.

    .. code-block:: yaml

        team:
          win_mssql_role.member_absent:
            - member: app
            - allow_remove: true
    """
    return _security.state(__salt__, __opts__, name, "server_role", instance_name,
                           membership_only=True, remove_members=[member], allow_remove=allow_remove)


def absent(name, instance_name="MSSQLSERVER", allow_drop=False):
    """Preview a guarded drop. Missing principals are a no-op.

    .. code-block:: yaml

        retired:
          win_mssql_role.absent:
            - allow_drop: true
    """
    return _security.state(__salt__, __opts__, name, "server_role", instance_name,
                           absent=True, allow_drop=allow_drop)
