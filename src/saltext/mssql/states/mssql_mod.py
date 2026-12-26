"""
Salt state module
"""

import logging
import typing

if typing.TYPE_CHECKING:
    from saltext.mssql.utils._types import SaltLogger
    from saltext.mssql.utils._types import __salt__

log: "SaltLogger" = logging.getLogger(__name__)  # type: ignore

__virtualname__ = "mssql"


def __virtual__():
    # To force a module not to load return something like:
    #   return (False, "The mssql state module is not implemented yet")

    # Replace this with your own logic
    if "mssql.example_function" not in __salt__:
        return False, "The 'mssql' execution module is not available"
    return __virtualname__


def exampled(name):
    """
    This example function should be replaced
    """
    ret = {"name": name, "changes": {}, "result": False, "comment": ""}
    value = __salt__["mssql.example_function"](name)
    if value == name:
        ret["result"] = True
        ret["comment"] = f"The 'mssql.example_function' returned: '{value}'"
    return ret
