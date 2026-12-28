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
        if type(__opts__.get("test", False)) is not bool:
            raise ValueError("Invalid test mode")
        inspect = __salt__["win_mssql_backup.s3_credential_plan"]
        plan = inspect(profile, name, instance_name)
        if plan.get("result") is not True or plan.get("credential_name") != name:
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
            if after.get("result") is not True or after.get("credential_name") != name or after.get("exists") is not True:
                raise ValueError("Credential not verified")
            ret.update(result=True, comment="Verified SQL credential metadata")
            if result["changed"]:
                ret["changes"] = {"created": name}
    except Exception:
        ret["comment"] = "Credential creation failed or unverified; inspect SQL metadata"
    return ret


def credential_absent(name, instance_name="MSSQLSERVER", allow_drop=False, *, s3_only=True):
    """Preview or remove an exact S3 credential. General SQL scope requires s3_only=False.

    .. code-block:: yaml

        remove-lab-credential:
          win_mssql_backup.credential_absent:
            - name: s3://store.invalid/lab
            - allow_drop: true
    """
    ret = {"name": name, "result": False, "changes": {}, "comment": ""}
    try:
        test = __opts__.get("test", False)
        if any(type(flag) is not bool for flag in (allow_drop, test, s3_only)):
            raise ValueError("Invalid flag")
        inspect = __salt__["win_mssql_backup.credential_info"]
        current = inspect(name, instance_name, s3_only=s3_only)
        if current.get("result") is not True or type(current.get("exists")) is not bool:
            raise ValueError("Unknown credential status")
        if not current["exists"] and current["credential"] is None:
            ret.update(result=True, comment="SQL Server credential is already absent")
            return ret
        row = current["credential"]
        if (not current["exists"] or row["name"] != name
                or (s3_only and row["credential_identity"] != "S3 Access Key")):
            raise ValueError("Unexpected credential")
        if not allow_drop:
            ret["comment"] = "Dropping credentials requires allow_drop=True"
        elif test:
            ret.update(result=None, changes={"removed": name}, comment="Credential would be dropped")
        else:
            result = __salt__["win_mssql_backup.drop_credential"](
                name, instance_name=instance_name, confirm=True, s3_only=s3_only
            )
            if (result.get("result") is not True or result.get("credential_name") != name
                    or type(result.get("changed")) is not bool):
                raise ValueError("Credential removal failed")
            after = inspect(name, instance_name, s3_only=s3_only)
            if (after.get("result") is not True or after.get("exists") is not False
                    or after["credential"] is not None):
                raise ValueError("Removal not verified")
            ret.update(result=True, comment="Verified credential absence")
            if result["changed"]:
                ret["changes"] = {"removed": name}
    except Exception:
        ret["comment"] = "Credential removal failed or unverified; inspect SQL metadata"
    return ret
