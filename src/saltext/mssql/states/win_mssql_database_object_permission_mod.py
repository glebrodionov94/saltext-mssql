"""Manage direct schema or object permissions on a local SQL Server instance."""

from saltext.mssql.utils._permission_state import permission_state as _apply

__virtualname__ = "win_mssql_database_object_permission"


def __virtual__():
    if "win_mssql_permission.manage" not in __salt__:
        return False, "win_mssql_permission is unavailable"
    return __virtualname__


def managed(
    name,
    database,
    schema_name,
    object_type,
    settings={},
    object_name=None,
    instance_name="MSSQLSERVER",
    exclude=None,
    exact=False,
    allow_revoke=False,
    allow_cascade=False,
):
    """Preview direct permissions or verify changes. Matching groups are a no-op.

    .. code-block:: yaml

        reporting_rights:
          win_mssql_database_object_permission.managed:
            - name: Reports
            - database: ERP
            - schema_name: reporting
            - object_type: Schema
            - settings:
                grant: [SELECT]
    """
    if object_type == "Schema":
        scope, object_type = "schema", None
    elif object_type in ("Table", "View", "StoredProcedure"):
        scope = "object"
    else:
        return {
            "name": name,
            "result": False,
            "changes": {},
            "comment": "object_type must be Schema, Table, View or StoredProcedure",
        }
    return _apply(
        name,
        __salt__,
        __opts__,
        principal=name,
        scope=scope,
        database=database,
        schema_name=schema_name,
        object_type=object_type,
        permissions=settings,
        object_name=object_name,
        instance_name=instance_name,
        exclude=exclude,
        exact=exact,
        allow_revoke=allow_revoke,
        allow_cascade=allow_cascade,
    )
