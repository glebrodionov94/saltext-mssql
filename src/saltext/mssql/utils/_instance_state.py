"""Salt state result adapter for local instance and mail operations."""


def apply(state_name, function, opts, **kwargs):
    result = {"name": state_name, "changes": {}, "result": False, "comment": ""}
    try:
        test = opts.get("test", False)
        if type(test) is not bool:
            result["comment"] = "test must be a boolean"
            return result
        response = function(confirm=not test, test=test, **kwargs)
        status = response["result"]
        changes = response.get("changes", {})
        if type(status) is not bool and not (test and status is None):
            raise ValueError("Invalid operation result")
        if not isinstance(changes, dict):
            raise ValueError("Invalid operation changes")
        result["result"] = None if test and status is True and changes else status
        result["changes"] = {} if test and status is False else changes
        result["comment"] = response.get("error") or response.get("comment", "")
        for field in ("uncertain", "restart_pending"):
            if field in response and (response[field] is None or type(response[field]) is bool):
                result[field] = response[field]
        if response.get("uncertain") is True and response.get("restart_required") is None:
            result["restart_required"] = None
        elif response.get("restart_required") is True:
            result["restart_required"] = True
    except Exception:
        # Provider exceptions may include credentials or connection strings.
        result.update(
            result=False,
            comment="SQL Server operation failed unexpectedly. Check the target before retrying.",
        )
    return result