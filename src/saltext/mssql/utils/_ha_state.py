"""Common state adapter for local SQL Server HA resources."""


def apply(name, salt, opts, resource, instance_name, ensure, group=None, allow_drop=False, **fields):
    """Preserve partial completion details when a later autocommit statement fails."""
    result = {"name": name, "result": False, "changes": {}, "comment": ""}
    try:
        preview = opts.get("test", False)
        if type(preview) is not bool:
            raise ValueError
        response = salt["win_mssql_ha.manage"](
            resource=resource,
            name=name,
            group=group,
            properties={key: value for key, value in fields.items() if value is not None},
            ensure=ensure,
            instance_name=instance_name,
            allow_drop=allow_drop,
            test=preview,
            confirm=not preview,
        )
        for key in ("progress", "error_code"):
            if key in response:
                result[key] = response[key]
        result["result"] = response["result"]
        result["changes"] = response.get("changes", {})
        result["comment"] = response.get("error") or response.get("comment", "")
    except Exception:
        result.update(result=False, comment="Local SQL Server operation failed; check the target before retrying")
    return result
