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
        preview = opts.get("test", False)
        if type(preview) is not bool or type(allow_drop) is not bool:
            raise ValueError
        response = function(ensure=ensure, confirm=not preview, test=preview, **kwargs)
        status = response["result"]
        if type(status) is not bool and not (status is None and preview):
            raise ValueError
        if not isinstance(response.get("changes"), dict):
            raise ValueError
        ret["result"] = status
        ret["comment"] = response.get("error") or response.get("comment", "")
        if status is not False or (not preview and response.get("committed") is True):
            ret["changes"] = response["changes"]
    except Exception:
        ret.update(result=False, comment="SQL Agent operation failed; inspect before retrying.")
    return ret
