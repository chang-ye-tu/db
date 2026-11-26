"""minidb: the teaching relational database engine of the course "Database Management", Chapters 6-9 (pure Python).

    from minidb import Database
    db = Database("demo.db")
    db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)")

Chapters 6 and 7 use only the storage and index modules (minidb.page, minidb.btree, ...), not the SQL
front end; so Database and the other names are loaded when first used (loading the ANTLR parser takes
a fraction of a second).
"""

from .errors import (BindError, DataError, DeadlockError, Error, IntegrityError, NotSupported, SQLSyntaxError,
                     TransactionError)

__all__ = ["Database", "Connection", "Result", "Error", "SQLSyntaxError", "NotSupported", "BindError",
           "DataError", "IntegrityError", "TransactionError", "DeadlockError"]


def __getattr__(name):
    if name in ("Database", "Connection", "Result"):
        from . import db
        return getattr(db, name)
    raise AttributeError(f"module 'minidb' has no attribute {name!r}")
