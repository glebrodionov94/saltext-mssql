saltext.mssql.utils._types
==========================

.. automodule:: saltext.mssql.utils._types
    :members: SaltLogger, SaltLoader, SaltResource

Typed Salt globals
------------------

Use these declarations only under ``if TYPE_CHECKING:``. Salt supplies the
objects at runtime. Check the loader before using a name: for example,
``__salt__`` in a runner does not expose the Minion's execution functions.

.. literalinclude:: ../../../src/saltext/mssql/utils/_types.py
    :language: python
    :start-at: # 1. Global configuration/data.
