"""
Salt grain module
"""

import logging
import typing

if typing.TYPE_CHECKING:
    from saltext.mssql.utils._types import SaltLogger
    from saltext.mssql.utils._types import __opts__

log: "SaltLogger" = logging.getLogger(__name__)  # type: ignore

__virtualname__ = "mssql"


def __virtual__():
    # To force a module not to load return something like:
    #   return (False, "The mssql grain module is not implemented yet")
    return __virtualname__


def example_grain():
    """
    This example function should be replaced.

    All public functions in this module are called without arguments
    and must return a dict of grains, which is merged into the
    minion's grains.
    """
    return {"mssql_example": "This grain should be replaced"}
