"""Opt-in identity-specific SQL Server state."""

from saltext.mssql.utils import _operation

__virtualname__ = "win_mssql_identity"
_MANAGE = "win_mssql_identity.manage_language"


def __virtual__():
    if _MANAGE not in __salt__:
        return False, "The win_mssql_identity execution module is not available"
    return __virtualname__


def language(name, language, expected_sid, instance_name="MSSQLSERVER", allow_change=False):
    """Set only the default language of an existing SID-pinned SQL login.

    Require literal allow_change: true. Preview reports drift without writes;
    a matching login returns success and no changes, including in test mode.

    .. code-block:: yaml

        app:
          win_mssql_identity.language:
            - language: Deutsch
            - expected_sid: '0x00112233445566778899AABBCCDDEEFF'
            - allow_change: true
    """
    ret = {"name": name, "result": False, "changes": {}, "comment": ""}
    test = __opts__.get("test", False)
    if allow_change is not True or type(test) is not bool:
        ret["comment"] = "Require allow_change: true and boolean test mode"
        return ret
    outcome = __salt__[_MANAGE](name=name, language=language, expected_sid=expected_sid,
                                instance_name=instance_name, test=test, confirm=not test)
    return _operation.state(name, outcome, test)
