"""Map SQL permission plans and failures to standard Salt state returns."""

from saltext.mssql.utils import _operation


def permission_state(state_name, salt, opts, *, permissions, **kwargs):
    """Use exactly the same planner for policy and endpoint CONNECT states."""
    test = opts.get("test", False)
    if type(test) is not bool:
        return dict(name=state_name, result=False, changes={}, comment="test must be a boolean")
    try:
        reply = salt["win_mssql_permission.manage"](
            settings=permissions, test=test, confirm=not test, **kwargs
        )
    except Exception:
        return dict(name=state_name, result=False, changes={},
                    comment="Permission operation failed; inspect before retrying")
    return _operation.state(state_name, reply, test)
