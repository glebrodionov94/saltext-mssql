"""Manage the unattended entry of one local native-mode report server."""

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
    preview = bool(__opts__.get("test"))
    try:
        response = __salt__[_FUNCTION](
            name=name,
            expected_account=expected_account,
            allow_remove=allow_remove,
            confirm=not preview,
            test=preview,
        )
        return {
            "name": name,
            "result": response["result"],
            "changes": response["changes"],
            "comment": response.get("error") or response["comment"],
        }
    except Exception:
        return {
            "name": name,
            "result": False,
            "changes": {},
            "comment": "Unattended account operation failed; inspect before retrying",
        }
