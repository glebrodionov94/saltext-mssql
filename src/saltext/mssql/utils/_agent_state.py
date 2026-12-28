"""Common Salt return handling for backup policy and calendar states."""

from saltext.mssql.utils import _operation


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
        if response.get("status") in ("applied", "partial") and response.get("committed") is not True:
            raise ValueError
        if response.get("status") == "uncertain" and response.get("changes"):
            raise ValueError
        return _operation.state(state_name, response, preview)
    except Exception:
        ret.update(result=False, comment="SQL Agent operation failed; inspect before retrying.")
    return ret
