"""Salt state result adapter for local instance and mail operations."""


def apply(state_name, function, opts, **kwargs):
    result = {"name": state_name, "changes": {}, "result": False, "comment": ""}
    try:
        test = bool(opts.get("test"))
        response = function(confirm=not test, test=test, **kwargs)
        result["result"] = response["result"]
        result["changes"] = response.get("changes", {})
        result["comment"] = response.get("error") or response.get("comment", "")
        if response.get("restart_required"):
            result["restart_required"] = True
    except Exception:
        # Provider exceptions may include credentials or connection strings.
        result.update(
            result=False,
            comment="SQL Server operation failed unexpectedly. Check the target before retrying.",
        )
    return result
