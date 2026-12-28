"""Shared SQL option validation and planning; readers are supplied by the caller."""

import re

from saltext.mssql.utils._connection import _local_server

FLAG = "show advanced options"
READ_ERROR = "Cannot read SQL Server configuration"


class Refusal(ValueError):
    """Safe configuration diagnostic, never raw driver text."""


def normalize(row):
    """Accept only SQL bit or its exact integer driver representation."""
    result = dict(row)
    for key in ("is_dynamic", "is_advanced"):
        bit = row[key]
        if type(bit) not in (int, bool) or bit not in (0, 1):
            raise Refusal(READ_ERROR)
        result[key] = bool(bit)
    if (not isinstance(row["name"], str) or not row["name"].strip()
            or any(type(row[k]) is not int for k in ("value", "value_in_use", "minimum", "maximum"))
            or row["minimum"] > row["maximum"]):
        raise Refusal(READ_ERROR)
    return result


def catalog(rows):
    result = {}
    for raw in rows:
        row = normalize(raw)
        key = row["name"].casefold()
        if key in result:
            raise Refusal(READ_ERROR)
        result[key] = row
    if not result:
        raise Refusal(READ_ERROR)
    return result


def verified_delta(result, name, desired):
    """Accept failure progress only for a verified target plus failed cleanup."""
    if result.get("status") not in ("applied", "partial", "noop"):
        if result.get("result") is True:
            raise Refusal("Invalid configuration receipt")
        return {}
    delta = result.get("changes")
    if (result["status"] == "noop") != (delta == {}) or (
        result.get("result") is not (result["status"] != "partial")
    ):
        raise Refusal("Invalid configuration receipt")
    if result.get("result") is not True:
        if (result.get("result") is not False or not result.get("cleanup_error")
                or result.get("name", "").casefold() != name.casefold()
                or type(result.get("value")) is not int or result["value"] != desired
                or type(result.get("value_in_use")) is not int
                or type(result.get("is_dynamic")) is not bool
                or (result["is_dynamic"] and pending_change(result))):
            return {}
    if delta == {}:
        return {}
    if not isinstance(delta, dict) or len(delta) != 1:
        raise Refusal("Invalid configuration receipt")
    field, = delta
    pair = delta[field]
    if (field not in ("value", "value_in_use") or not isinstance(pair, dict)
            or set(pair) != {"old", "new"} or any(type(v) is not int for v in pair.values())
            or pair["new"] != desired or pair["old"] == desired):
        raise Refusal("Invalid configuration delta")
    return delta


def validate_value(option, value):
    value = integer(value)
    if not option["minimum"] <= value <= option["maximum"]:
        raise Refusal(
            f"{option['name']} must be between {option['minimum']} and {option['maximum']}"
        )
    return value


def pending_change(row):
    # SQL Server reports these effective defaults even on a clean instance.
    return row["value"] != row["value_in_use"] and not (
        row["is_dynamic"]
        and row["value"] == 0
        and (row["name"].casefold(), row["value_in_use"])
        in {
            ("min server memory (mb)", 16),
            ("max server memory (mb)", 2147483647),
        }
    )


def plan(option, value, reader, instance):
    """Return the desired integer, changes and temporary advanced-option need."""
    pending = option["pending_options"]
    desired = validate_value(option, value)
    changes = {}
    if option["value"] != desired:
        changes["value"] = {"old": option["value"], "new": desired}
    elif option["name"].casefold() == FLAG and option["value_in_use"] != desired:
        changes["value_in_use"] = {"old": option["value_in_use"], "new": desired}
    elif option["is_dynamic"] and pending_change(option):
        raise Refusal(f"{option['name']} is not active; inspect before retrying")
    if changes and pending:
        raise Refusal("Pending SQL Server options: " + ", ".join(pending))
    temporary = False
    if changes and option["is_advanced"] and option["name"].casefold() != FLAG:
        temporary = advanced_value(instance, reader) == 0
        if temporary and pending_change(option):
            raise Refusal(f"Enabling advanced options could activate pending {option['name']}")
    return desired, changes, temporary


def read(name, instance, reader):
    # A Salt reader can raise or return a failure containing provider details.
    try:
        info = reader(name, instance)
    except Exception:
        raise Refusal(READ_ERROR) from None
    if not isinstance(info, dict) or info.get("result") is not True:
        raise Refusal(READ_ERROR)
    if info.get("exists") is not True:
        raise Refusal(f"Unknown configuration option {name!r}")
    try:
        option = normalize(info["option"])
        if option["name"].casefold() != name.casefold():
            raise Refusal(READ_ERROR)
    except Exception:
        raise Refusal(READ_ERROR) from None
    return {**option, "pending_options": info.get("pending_options", {})}


def advanced_value(instance, reader):
    row = read(FLAG, instance, reader)
    values = (row["value"], row["value_in_use"])
    if any(type(v) is not int for v in values) or values not in ((0, 0), (1, 1)):
        raise Refusal("Ambiguous configured/active show advanced options")
    return values[0]


def read_plan(name, value, instance, reader):
    """Plan a single option using the same snapshot for values and pending flags."""
    option = read(name, instance, reader)
    desired, changes, enable = plan(option, value, reader, instance)
    return option, desired, changes, enable


def guard(instance, test, confirm):
    if type(test) is not bool or type(confirm) is not bool or not (test or confirm):
        raise Refusal("Use test=True or confirm=True")
    try:
        _local_server(instance)
    except ValueError:
        raise Refusal("Specify a local SQL instance_name") from None


def integer(value):
    if isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]+", value):
        try:
            return int(value)
        except ValueError:
            pass
    if type(value) is not int:
        raise Refusal("SQL Server configuration requires an integer")
    return value


def item(row, instance):
    name = row["name"]
    settings = {}
    if (row["minimum"] <= row["value"] <= row["maximum"]
            and not (row["is_dynamic"] and pending_change(row))
            and not (name.casefold() == "max server memory (mb)" and row["value"] == 0)):
        settings[name] = row["value"]
    return {"id": {"name": name}, "scope": {"instance_name": instance}, "settings": settings,
            "state": {k: row[k] for k in ("minimum", "maximum", "is_dynamic", "is_advanced",
                                          "value", "value_in_use")}}


def option(reader, name, instance):
    """Validate the public option selector before using it as a planner input."""
    reply = reader(name, instance)
    if reply["result"] is not True or reply["exists"] is not True:
        raise Refusal(READ_ERROR)
    target = reply["item"]
    if target["scope"] != {"instance_name": instance} or not isinstance(reply["pending_options"], dict):
        raise Refusal(READ_ERROR)
    return {"result": True, "exists": True, "pending_options": reply["pending_options"],
            "option": dict(target["state"], name=target["id"]["name"])}
