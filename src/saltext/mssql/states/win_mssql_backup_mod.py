"""Idempotent states for native SQL Server backup credentials."""
from __future__ import annotations

__virtualname__ = "win_mssql_backup"

def __virtual__():
    if "win_mssql_backup.credential_info" not in __salt__:
        return False, "The win_mssql_backup execution module is not available"
    return __virtualname__

def credential_present(name, profile, instance_name="MSSQLSERVER"):
    """Ensure the named SQL Server S3 credential exists.

    The secret is sourced from protected Pillar by the execution module. SQL
    Server does not expose credential secrets for comparison; use rotate=True
    only when intentionally replacing an existing secret.
    """
    ret = {"name": name, "result": True, "changes": {}, "comment": ""}
    try:
        current = __salt__["win_mssql_backup.credential_info"](name, instance_name)
        if not current.get("result"):
            ret.update(result=False, comment=current.get("error", "Unable to inspect credential"))
            return ret
        if current.get("exists"):
            ret["comment"] = "SQL Server credential already exists; secret value is not readable for drift detection"
            return ret
        if __opts__.get("test"):
            ret.update(result=None, changes={"created": name}, comment=f"Credential {name!r} would be created")
            return ret
        result = __salt__["win_mssql_backup.create_s3_credential"](
            profile, instance_name=instance_name, confirm=True
        )
        if not result.get("result"):
            ret.update(result=False, comment=result.get("error", "Credential creation failed"))
            return ret
        ret.update(changes={"created": name}, comment=f"Created credential {name!r}")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret

def credential_absent(name, instance_name="MSSQLSERVER", allow_drop=False):
    """Ensure a SQL Server credential is absent; deletion requires allow_drop=True."""
    ret = {"name": name, "result": True, "changes": {}, "comment": ""}
    try:
        current = __salt__["win_mssql_backup.credential_info"](name, instance_name)
        if not current.get("result"):
            ret.update(result=False, comment=current.get("error", "Unable to inspect credential"))
            return ret
        if not current.get("exists"):
            ret["comment"] = "SQL Server credential is already absent"
            return ret
        if allow_drop is not True:
            ret.update(result=False, comment="Dropping credentials requires allow_drop=True")
            return ret
        if __opts__.get("test"):
            ret.update(result=None, changes={"removed": name}, comment=f"Credential {name!r} would be dropped")
            return ret
        result = __salt__["win_mssql_backup.drop_credential"](
            name, instance_name=instance_name, confirm=True
        )
        if not result.get("result"):
            ret.update(result=False, comment=result.get("error", "Credential removal failed"))
            return ret
        ret.update(changes={"removed": name}, comment=f"Dropped credential {name!r}")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret
