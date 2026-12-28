"""Map SQL permission plans and failures to standard Salt state returns."""


def permission_state(state_name, salt, opts, **kwargs):
    """Use exactly the same planner in test and apply modes."""
    result = {"name": state_name, "result": False, "changes": {}, "comment": ""}
    try:
        preview = opts.get("test", False)
        if type(preview) is not bool:
            result["comment"] = "test must be a boolean"
            return result
        response = salt["win_mssql_permission.manage"](test=preview, confirm=not preview, **kwargs)
        result["comment"] = response.get("error") or response.get("comment", "")
        result["result"] = response["result"]
        result["changes"] = response["changes"] if result["result"] is not False else response.get("confirmed", {})
    except Exception:
        result.update(result=False, comment="Permission operation failed; inspect before retrying")
    return result
