"""Map SQL permission plans and failures to standard Salt state returns."""


def permission_state(state_name, salt, opts, **kwargs):
    """Use exactly the same planner in test and apply modes."""
    result = {"name": state_name, "result": False, "changes": {}, "comment": ""}
    try:
        preview = bool(opts.get("test"))
        response = salt["win_mssql_permission.manage"](test=preview, confirm=not preview, **kwargs)
        result["comment"] = response.get("error") or response.get("comment", "")
        result["result"] = response["result"]
        if result["result"] is not False:
            result["changes"] = response["changes"]
    except Exception as exc:
        result.update(result=False, comment=str(exc))
    return result
