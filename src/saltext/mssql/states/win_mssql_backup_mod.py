"""Idempotent states for native SQL Server backup credentials."""
from __future__ import annotations

from saltext.mssql.utils import _operation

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
    try:
        test = __opts__.get("test", False)
        if type(test) is not bool:
            raise ValueError
        inspect = __salt__["win_mssql_backup.s3_credential_plan"]
        plan = inspect(profile, name, instance_name)
        preview = _translate(name, plan, True, True)
        if preview["result"] is False or plan.get("exists") is not (plan["status"] == "noop"):
            raise ValueError
        if test or plan["exists"]:
            return preview
        reply = __salt__["win_mssql_backup.create_s3_credential"](
            profile, name=name, instance_name=instance_name, confirm=True
        )
        ret = _translate(name, reply, False, True)
        if ret["result"] is True:
            after = inspect(profile, name, instance_name)
            if after.get("exists") is not True or _translate(name, after, True, True)["result"] is not True:
                raise ValueError
        return ret
    except Exception:
        return dict(name=name, result=False, changes={},
                    comment="Credential creation failed or unverified; inspect SQL metadata")


def _translate(name, reply, test, present):
    if reply.get("credential_name") != name:
        raise ValueError
    ret = _operation.state(name, reply, test)
    if ret["changes"]:
        delta = ret["changes"]["exists"]
        if (set(ret["changes"]) != {"exists"} or set(delta) != {"old", "new"}
                or delta["old"] is not (not present) or delta["new"] is not present):
            raise ValueError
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
        item = current["item"]
        if not current["exists"] and item is None:
            return _operation.state(name, _operation.outcome("noop", "Credential already absent"), test)
        if (not current["exists"] or item["id"] != {"name": name}
                or item["scope"] != {"instance_name": instance_name}
                or (s3_only and item["state"]["credential_identity"] != "S3 Access Key")):
            raise ValueError
        if not allow_drop:
            ret["comment"] = "Dropping credentials requires allow_drop=True"
            return ret
        reply = __salt__["win_mssql_backup.drop_credential"](
            name, instance_name=instance_name, confirm=not test, test=test, s3_only=s3_only
        )
        result = _translate(name, reply, test, False)
        if not test and (result["result"] is True or result["changes"]):
            after = inspect(name, instance_name, s3_only=s3_only)
            if (after.get("result") is not True or after.get("exists") is not False
                    or after["item"] is not None):
                raise ValueError
        return result
    except Exception:
        ret["comment"] = "Credential removal failed or unverified; inspect SQL metadata"
        return ret
