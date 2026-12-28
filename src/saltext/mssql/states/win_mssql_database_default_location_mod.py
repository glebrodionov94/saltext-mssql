"""Manage local SQL Server default directories."""

from saltext.mssql.utils._instance_operation import apply as _apply

__virtualname__ = "win_mssql_database_default_location"
_FUNCTION = "win_mssql_instance.manage_location"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} is unavailable"
    return __virtualname__


def managed(name, path, instance_name="MSSQLSERVER"):
    """Use Data, Log or Backup as the state name. The directory must exist.

    Preview does not write; a matching override is unchanged.

    .. code-block:: yaml

        data_directory:
          win_mssql_database_default_location.managed:
            - name: Data
            - instance_name: ERP
            - path: 'D:/SQL/Data'
    """
    return _apply(
        name, __salt__[_FUNCTION], __opts__, location_type=name, path=path, instance_name=instance_name,
    )
