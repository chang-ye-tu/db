"""The engine's exceptions. The names follow Python's DB-API (PEP 249)."""


class Error(Exception):
    """The common base of the engine's exceptions."""


class SQLSyntaxError(Error):
    """The SQL text does not follow the grammar."""


class NotSupported(Error):
    """Grammatical SQL outside the subset this engine supports."""


class BindError(Error):
    """A name that is not found or is ambiguous, or is used wrongly (e.g. a column not in GROUP BY)."""


class DataError(Error):
    """A value out of range: an integer overflow in SUM or ABS, a hexadecimal literal that is too big, or a
    parameter that is not NULL, an INTEGER, a REAL or a TEXT value."""


class IntegrityError(Error):
    """A broken constraint: NOT NULL, PRIMARY KEY, UNIQUE."""


class TransactionError(Error):
    """A transaction used wrongly, e.g. COMMIT without BEGIN."""


class DeadlockError(TransactionError):
    """A deadlock: this transaction was chosen as the victim and has been rolled back."""
