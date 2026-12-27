"""Shared SQL option validation and planning; readers are supplied by the caller."""

import re

FLAG = "show advanced options"
READ_ERROR = "Cannot read SQL Server configuration"


def validate_value(option, value):
    if isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]+", value):
        value = int(value)
    if type(value) is not int:
        raise ValueError("SQL Server configuration requires an integer")
    if not option["minimum"] <= value <= option["maximum"]:
        raise ValueError(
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
        raise ValueError(f"{option['name']} is not active; inspect before retrying")
    if changes and pending:
        raise ValueError("Pending SQL Server options: " + ", ".join(pending))
    temporary = False
    if changes and option["is_advanced"] and option["name"].casefold() != FLAG:
        temporary = advanced_value(instance, reader) == 0
        if temporary and pending_change(option):
            raise ValueError(f"Enabling advanced options could activate pending {option['name']}")
    return desired, changes, temporary


def read(name, instance, reader):
    # A Salt reader can raise or return a failure containing provider details.
    try:
        info = reader(name, instance)
    except Exception:
        raise ValueError(READ_ERROR) from None
    if not isinstance(info, dict) or info.get("result") is not True:
        raise ValueError(READ_ERROR)
    if not info.get("exists"):
        raise ValueError(f"Unknown configuration option {name!r}")
    option = info["option"]
    if type(option.get("value")) is not int or type(option.get("value_in_use")) is not int:
        raise ValueError(READ_ERROR)
    return {**option, "pending_options": info.get("pending_options", {})}


def advanced_value(instance, reader):
    row = read(FLAG, instance, reader)
    values = (row["value"], row["value_in_use"])
    if any(type(v) is not int for v in values) or values not in ((0, 0), (1, 1)):
        raise ValueError("Ambiguous configured/active show advanced options")
    return values[0]


def read_plan(name, value, instance, reader):
    """Plan a single option using the same snapshot for values and pending flags."""
    option = read(name, instance, reader)
    desired, changes, enable = plan(option, value, reader, instance)
    return option, desired, changes, enable
