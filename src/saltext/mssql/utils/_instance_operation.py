"""Translate synchronous instance operations; no loader globals or provider access."""

from saltext.mssql.utils import _operation


def apply(state_name, function, opts, **kwargs):
    """Only a literal boolean Salt test flag can authorize the execution call."""
    test = opts.get("test", False)
    if type(test) is not bool:
        return dict(name=state_name, result=False, changes={}, comment="test must be a boolean")
    try:
        reply = function(confirm=not test, test=test, **kwargs)
        result = _operation.state(state_name, reply, test)
        # Do not project operational metadata from a rejected success receipt.
        if result["result"] is not False or (
            not test and isinstance(reply, dict) and reply.get("result") is False
            and reply.get("status") in ("failed", "partial", "uncertain")
            and result["changes"] == reply.get("changes")
        ):
            for key in ("manual_intervention_required", "restart_required", "restart_pending"):
                if key in reply and (type(reply[key]) is bool or reply[key] is None):
                    result[key] = reply[key]
            activation = reply.get("activation")
            if (isinstance(activation, dict) and activation.get("phase") in ("observed", "planned")
                    and isinstance(activation.get("pending_restart"), list)
                    and all(isinstance(v, str) for v in activation["pending_restart"])):
                result["activation"] = {key: activation[key] for key in ("phase", "pending_restart")}
            fields = reply.get("changed_fields")
            if isinstance(fields, dict) and all(k in result["changes"] and v in ("value", "value_in_use")
                                                for k, v in fields.items()):
                result["changed_fields"] = fields
        return result
    except Exception:
        return dict(name=state_name, result=False, changes={},
                    comment="SQL Server operation failed unexpectedly. Inspect before retrying.")
