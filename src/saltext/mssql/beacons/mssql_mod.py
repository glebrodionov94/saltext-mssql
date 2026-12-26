"""
Salt beacon module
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
    #   return (False, "The mssql beacon module is not implemented yet")
    return __virtualname__


def validate(config):
    """
    Validate the beacon configuration.
    """
    if not isinstance(config, list):
        return False, "Configuration for mssql beacon must be a list"
    return True, "Valid beacon configuration"


def beacon(config):
    """
    Watch for events and return them for processing.

    Must return a list of dicts, each one representing the data of a
    single event. An optional ``tag`` key is appended to the event tag
    instead.
    """
    raise NotImplementedError
