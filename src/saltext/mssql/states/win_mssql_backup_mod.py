"""Idempotent states for native SQL Server backup credentials."""
from __future__ import annotations

__virtualname__ = "win_mssql_backup"

def __virtual__():
    if "win_mssql_backup.credential_info" not in __salt__:
        return False, "The win_mssql_backup execution module is not available"
    return __virtualname__

def credential_present(name, profile, instance_name="MSSQLSERVER"):
    """Preview or create only the exact profile URI. Never rotate existing secrets.

    .. code-block:: yaml

        s3://store.invalid/lab:
          win_mssql_backup.credential_present:
            - profile: lab
    """
    ret = {"name": name, "result": False, "changes": {}, "comment": ""}
    try:
        inspect = __salt__["win_mssql_backup.s3_credential_plan"]
        plan = inspect(profile, name, instance_name)
        if not plan.get("result") or plan.get("credential_name") != name:
            ret["comment"] = "Check S3 profile, exact URI, native connector support and SQL identity"
        elif plan.get("exists") is True:
            ret.update(result=True, comment="Credential already exists; secret left unchanged")
        elif plan.get("exists") is not False:
            ret["comment"] = "Unknown credential status"
        elif __opts__.get("test"):
            ret.update(result=None, changes={"created": name}, comment="Credential would be created")
        else:
            result = __salt__["win_mssql_backup.create_s3_credential"](
                profile, instance_name=instance_name, confirm=True, expected_name=name
            )
            if (result.get("result") is not True or result.get("credential_name") != name
                    or type(result.get("changed")) is not bool):
                raise ValueError("Credential creation failed")
            after = inspect(profile, name, instance_name)
            if not after.get("result") or after.get("credential_name") != name or after.get("exists") is not True:
                raise ValueError("Credential not verified")
            ret.update(result=True, comment="Verified SQL credential metadata")
            if result["changed"]:
                ret["changes"] = {"created": name}
    except Exception:
        ret["comment"] = "Credential creation failed or unverified; inspect SQL metadata"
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
