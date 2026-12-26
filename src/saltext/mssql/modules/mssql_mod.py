"""
Salt execution module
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
    #   return (False, "The mssql execution module is not implemented yet")
    return __virtualname__


def example_function(text):
    """
    This example function should be replaced

    CLI Example:

    .. code-block:: bash

        salt '*' mssql.example_function text="foo bar"
    """
    return __salt__["test.echo"](text)
