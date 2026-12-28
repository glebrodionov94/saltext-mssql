"""Configure a SQL service identity through the local SQL WMI provider."""

from saltext.mssql.utils._instance_operation import apply as _apply

__virtualname__ = "win_mssql_service_account"
_FUNCTION = "win_mssql_host.manage_service_account"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def managed(name, account, instance_name="MSSQLSERVER", password_profile=None, force=False):
    r"""Use the service type as name. Preview never writes. Matching identities
    are unchanged unless force refreshes a regular password on every run.
    Observed SID mismatch (restart_pending) is separate from restart_required.

    .. code-block:: yaml

        engine_account:
          win_mssql_service_account.managed:
            - name: DatabaseEngine
            - instance_name: MSSQLSERVER
            - account: 'EXAMPLE\sqlsvc$'
    """
    return _apply(
        name, __salt__[_FUNCTION], __opts__, service_type=name, account=account,
        instance_name=instance_name, password_profile=password_profile, force=force,
    )
