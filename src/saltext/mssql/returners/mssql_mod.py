"""
Salt returner module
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
    #   return (False, "The mssql returner module is not implemented yet")
    return __virtualname__


def returner(ret):
    """
    Deliver the minion return data to an external system.
    """
    raise NotImplementedError
