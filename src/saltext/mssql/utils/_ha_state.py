"""Translate synchronous local SQL operations, retaining safe progress and activation facts."""

from saltext.mssql.utils import _operation


def run(label, function, opts, **kwargs):
    try:
        preview = opts.get("test", False)
        if type(preview) is not bool:
            raise ValueError
        reply = function(test=preview, confirm=not preview, **kwargs)
        result = _operation.state(label, reply, preview)
        for key in ("progress", "restart_required", "restart_required_after", "diagnostic_status",
                    "runtime", "enabled", "group_edits"):
            if key in reply:
                result[key] = reply[key]
        return result
    except Exception:
        return dict(name=label, result=False, changes={},
                    comment="Local SQL Server operation failed; check the target before retrying")


def apply(name, salt, opts, resource, instance_name, ensure, group=None, allow_drop=False,
          settings={}, allow_disruption=False):
    return run(name, salt.get("win_mssql_ha.manage"), opts, resource=resource, name=name,
               group=group, settings=settings, ensure=ensure, instance_name=instance_name,
               allow_drop=allow_drop, allow_disruption=allow_disruption)
