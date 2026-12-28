"""Shared SQL option validation and planning; readers are supplied by the caller."""

import re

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
    delta = result.get("changes")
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
    if isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]+", value):
        value = int(value)
    if type(value) is not int:
        raise Refusal("SQL Server configuration requires an integer")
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
