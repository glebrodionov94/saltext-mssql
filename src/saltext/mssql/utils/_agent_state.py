"""Common Salt return handling for local SQL Agent states."""


def apply_agent_state(state_name, function, opts, ensure, allow_drop=False, **kwargs):
    """Use one plan for preview and apply, with explicit opt-in for removal."""
    ret = {"name": state_name, "result": False, "changes": {}, "comment": ""}
    if ensure not in ("present", "absent"):
        ret["comment"] = "ensure must be present or absent"
        return ret
    if ensure == "absent" and allow_drop is not True:
        ret["comment"] = "Removing SQL Agent configuration requires allow_drop=True"
        return ret
    try:
        preview = bool(opts.get("test"))
        response = function(ensure=ensure, confirm=not preview, test=preview, **kwargs)
        ret["result"] = response["result"]
        ret["comment"] = response.get("error") or response.get("comment", "")
        if ret["result"] is not False:
            ret["changes"] = response["changes"]
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
    return ret
