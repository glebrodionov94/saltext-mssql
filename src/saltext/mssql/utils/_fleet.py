"""Shared, closed projection of local inventory results."""
import re
from datetime import datetime, timezone


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def valid_version(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){1,3}", value) is not None


def instances(payload):
    rows = payload.get("instances")
    if not isinstance(rows, list):
        return None
    result = []
    for row in rows:
        if not isinstance(row, dict):
            return None
        name = row.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[\w$#-]{1,128}", name):
            return None
        status = row.get("probe_status")
        if status not in ("available", "unavailable"):
            return None
        item = {"name": name, "probe_status": status}
        instance_id = row.get("instance_id")
        if isinstance(instance_id, str) and re.fullmatch(r"[\w.$#-]{1,128}", instance_id):
            item["instance_id"] = instance_id
        version = row.get("product_version")
        if valid_version(version):
            item["product_version"] = version
        result.append(item)
    return result
