"""Manage the unattended entry of one local native-mode report server."""

from saltext.mssql.utils._reporting import apply_state as _apply

__virtualname__ = "win_mssql_rs_identity"
_FUNCTION = "win_mssql_rs_identity.remove_unattended_account"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def unattended_account_absent(name, expected_account, allow_remove=False):
    r"""Remove a matching unattended entry with allow_remove=True, not the Windows user.

    Return True without changes for an empty entry. In test mode return None
    for a planned removal without writing. A failed operation may still report
    an observed change; inspect the local configuration before retrying.

    .. code-block:: yaml

        remove-report-reader:
          win_mssql_rs_identity.unattended_account_absent:
            - name: SSRS
            - expected_account: 'LAB\Reader'
            - allow_remove: true
    """
    return _apply(
        name, __salt__.get(_FUNCTION), __opts__, name=name,
        expected_account=expected_account, allow_remove=allow_remove,
    )
