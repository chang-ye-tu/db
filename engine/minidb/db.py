"""Database and Connection: the layers joined together to run SQL.

    db = Database("demo.db")             # open the file; if it was not closed properly, recover first
    db.execute("CREATE TABLE ...")
    rows = db.execute("SELECT ... WHERE id = ?", (3,)).fetchall()
    con = db.connect()                    # another connection (Chapter 9: one for each of two threads)

Each statement is parsed (unless its text is in the parse cache), bound, planned and run. Without BEGIN, each
statement is a transaction of its own (autocommit).

Inputs of the SQL interface (Chapter 8): the SQL of sql/parser.py, with the values of sql/expr.py.
  * execute runs one statement; executescript one or more, without parameters; executemany one INSERT, UPDATE
    or DELETE, once for each tuple of parameters; explain one SELECT.
  * Parameters: exactly as many values as the statement has ?, each None, an int within 64 bits, a float or a
    str. As in sqlite3, a bool counts as the INTEGER 0 or 1 and a NaN as NULL. A wrong number of values raises
    BindError, a value of another kind or an int outside 64 bits DataError. load takes its values by the same
    rules.
  * A value stored in a column must be of its type: an INTEGER column also takes a REAL with an integer value,
    and a REAL column an INTEGER. A value that does not fit raises ValueError (NOT NULL, ranges) or TypeError
    (types), from Schema.check (Chapter 6); SQLite would convert '5' for an INTEGER column by its affinity.
  * A name that is not found raises BindError. CREATE and DROP run only when no transaction is open
    (TransactionError otherwise), and a checkpoint follows each. The indexes of a table t's PRIMARY KEY and
    UNIQUE constraints are named pk_t and uq_t_1, uq_t_2, ...; DROP INDEX refuses them (BindError), and no
    table or other index may take these names, in any letter case: CREATE TABLE t would then raise BindError
    after adding t, and t would stay without the indexes not yet made, whose constraints it would not enforce.
  * LIMIT and OFFSET take what SQLite takes: an INTEGER, or a REAL or TEXT number with an integer value ('2.0');
    anything else, NULL too, raises BindError. A negative LIMIT means no limit, a negative OFFSET counts as 0.
  * UPDATE and DELETE find every row to change before changing any (the Halloween problem, Chapter 8). UPDATE
    deletes a row and places it again, so its RID may change.

Concurrency has two levels (Chapter 9):
  * locks belong to transactions: rigorous two-phase locking of whole tables, waited for outside the latch, so
    that other transactions go on while one waits;
  * the latch, Database.latch, an RLock: one statement at a time reads and writes pages. It protects the data
    structures, not the isolation of transactions.
Recovery: a write-ahead log, and recovery when a file that was not closed properly is opened (Chapter 9).

Inputs of transactions, locks and recovery (Chapter 9):
  * BEGIN inside a transaction, and COMMIT or ROLLBACK outside one, raise TransactionError with SQLite's
    messages ("cannot start a transaction within a transaction", "cannot commit - no transaction is active",
    "cannot rollback - no transaction is active") and change nothing; so do Connection.begin, commit and
    rollback.
  * A statement that fails inside a transaction is undone alone, and the transaction goes on, as in SQLite; in
    autocommit, its transaction is rolled back. A statement stopped by a KeyboardInterrupt between two complete
    logged heap operations is treated the same way (test_txn.py), but one stopped inside a storage operation
    can leave the database inconsistent, so do not interrupt a write; one stopped while it waits for a lock
    can leave the wait in the wait-for graph, where it makes false deadlocks possible, until its transaction
    ends.
  * Each statement first locks its tables, S for a table it only reads and X for one it writes, in the order
    of FROM; a transaction keeps its locks to its end. A wait for a lock that is still blocked after lock_timeout
    seconds (0 to threading.TIMEOUT_MAX, else ValueError, or OverflowError for an int too large for a float)
    fails the statement with TransactionError, as a failed statement; the victim of a deadlock gets
    DeadlockError, and its whole transaction has been rolled back.
  * locking=False takes no locks: statements still run one at a time, but the anomalies of Chapter 9 can occur,
    and recovery's premise (e) does not hold (txn/recovery.py).
  * crash() simulates a crash (Appendix C): the pages in memory and the log's buffer are lost; open the file
    again to recover. After crash() or close(), every operation on the data (a statement, once parsed, load,
    a checkpoint, begin, commit and rollback) raises Error("the database is closed"); close() and crash() do
    nothing, and connect, parse, stats and reset_stats still work. A statement that was waiting for a lock
    ends with its error and undoes nothing.
"""

import math
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .btree import BPlusTree
from .buffer import BufferPool
from .catalog import SCHEMA_TABLE, Catalog, key_schema
from .errors import BindError, DataError, DeadlockError, Error, IntegrityError, NotSupported, TransactionError
from .page import PAGE_SIZE, SlottedPage
from .pager import Pager
from .record import Column, Schema
from .sort import ExternalSort
from .sql import ast
from .sql.binder import Rel, Scope, bind_expr, bind_select, conjuncts
from .sql.expr import compile_expr, truth
from .sql.parser import parse
from .sql.planner import Planner, resolver
from .txn.lock import S, X, LockManager, NoLocks, check_timeout
from .txn.recovery import compensate, redo, undo
from .txn.wal import WAL


def parameter(v):
    """A parameter's value as the engine holds it, by sqlite3's rules: None, an int within 64 bits, a float or a
    str; a bool is the INTEGER 0 or 1, a NaN is NULL. Any other value raises DataError."""
    if v is None or isinstance(v, str):
        return v
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int):
        if not -2**63 <= v < 2**63:
            raise DataError(f"the parameter {v} is outside the 64-bit INTEGERs")
        return v
    if isinstance(v, float):
        return None if math.isnan(v) else v
    raise DataError(f"a parameter of type {type(v).__name__} is not supported: only None, int, float and str")


def column_of(t, name: str) -> int:
    """The position of the column name in the table t (BindError if there is none)."""
    try:
        return t.schema.index_of(name)
    except KeyError:
        raise BindError(f"the table {t.name} has no column {name}") from None


@dataclass
class Txn:
    id: int
    records: list = field(default_factory=list)     # the insert, delete and newpage records this transaction wrote


@dataclass
class Result:
    columns: list
    rows: list
    rowcount: int = -1
    plan: object = None

    def fetchall(self) -> list:
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def __iter__(self):
        return iter(self.rows)


class Database:
    def __init__(self, path, page_size: int = PAGE_SIZE, pool_pages: int = 64, sort_memory_pages: int = 64,
                 locking: bool = True, lock_timeout: float = 10.0, fsync: bool = True):
        check_timeout(lock_timeout)                    # before any file is opened
        self.path = Path(path)
        self.sort_memory_pages = sort_memory_pages
        self.pager = Pager(self.path, page_size, fsync)
        new_file = self.pager.n_pages == 0               # a new data file: the catalog's page 0 is not made yet
        self.wal = WAL(str(self.path) + "-wal", fsync)
        self.wal.continue_after(self._max_page_lsn())   # a lost or new log file still continues the LSNs (Chapter 9)
        self.pool = BufferPool(self.pager, pool_pages, self.wal)
        self.catalog = Catalog(self.pool, self.wal)
        self.locks = LockManager(lock_timeout) if locking else NoLocks()
        self.latch = threading.RLock()
        self.active: dict[int, Txn] = {}
        self._parsed: dict[str, list] = {}
        self.statements = 0
        self.closed = False
        log = self.wal.records()
        self._next_txn = max((r["txn"] for r in log), default=0) + 1
        self.recovery = None                         # what recovery did; None if there was none
        if not new_file:
            if log and log[-1].get("shutdown"):      # closed properly last time
                self.checkpoint()                    # the new checkpoint has no such mark
            else:                                    # not closed properly, or the log was lost
                self.recovery = self._recover(log)   # recovery (Chapter 9)
        self.default = Connection(self)

    # ------------------------------------------------------------- shortcuts
    def connect(self) -> "Connection":
        return Connection(self)

    def execute(self, sql: str, params=()) -> Result:
        return self.default.execute(sql, params)

    def executemany(self, sql: str, seq_of_params) -> Result:
        return self.default.executemany(sql, seq_of_params)

    def executescript(self, sql: str) -> None:
        self.default.executescript(sql)

    def explain(self, sql: str, params=(), analyze: bool = False) -> str:
        return self.default.explain(sql, params, analyze)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def load(self, table: str, rows) -> int:
        """Load many rows into an empty table (like PostgreSQL's COPY): no log, and no index kept up row by row;
        the indexes are built once afterwards (external sort and bulk loading), then a checkpoint. Returns the
        number of rows. The values follow the rules of parameters (a bool is 0 or 1, a NaN is NULL).
        An error on the way (a row's type, NOT NULL, a duplicate key or a length) loads nothing: the table and
        its indexes are as before, and the error is raised. A crash on the way (db.crash()) writes nothing
        more: load keeps no log, so after a crash the table's contents are not guaranteed (Chapter 9's
        experiment)."""
        with self.latch:
            self._check_open()
            if self.active:
                raise TransactionError("load runs only when no transaction is open")
            t = self.catalog.table(table)
            if t.name == SCHEMA_TABLE or next(t.heap.scan(), None) is not None:
                raise BindError("load takes an empty table only")
            indexes = self.catalog.indexes_on(t.name)
            tail = t.heap._last_page()               # loading changes only this last page and the new pages after it
            with self.pool.page(tail) as p:
                before = bytes(p.data)
            seen = {ix.name: set() for ix in indexes if ix.unique}
            n = 0
            try:
                for row in rows:
                    row = t.schema.check(tuple(parameter(v) for v in row))
                    for ix in indexes:
                        key = ix.key_of(row)
                        if ix.unique and None not in key:
                            if key in seen[ix.name]:
                                raise IntegrityError(f"UNIQUE constraint: {t.name} has a duplicate "
                                                     f"({', '.join(ix.columns)}) = {key}")
                            seen[ix.name].add(key)
                    t.heap.insert(row)
                    n += 1
                self._rebuild_indexes(t, indexes)
            except BaseException:
                if not self.closed:                  # after a crash on the way (db.crash()) nothing may be written
                    with self.pool.page(tail, dirty=True) as p:
                        p.data[:] = before           # the last page restored: the pages after it leave the chain
                    t.heap._last = None
                    self._rebuild_indexes(t, indexes)    # also overwrites indexes maybe half built
                    self.checkpoint()
                raise
            self.checkpoint()
            return n

    def _rebuild_indexes(self, t, indexes) -> None:
        """Rebuild these indexes from the table as it is now; each root keeps its page number, so the new root is
        copied onto it."""
        for ix in indexes:
            root = self.build_index(t, ix.positions, ix.unique)
            with self.pool.page(root) as src, self.pool.page(ix.root, dirty=True) as dst:
                dst.data[:] = src.data

    # ------------------------------------------------------------- parsing
    def parse(self, sql: str) -> list:
        """Parse SQL text, or take its statements from the cache (ANTLR's Python runtime is not fast); the cache is
        emptied once it holds more than 1,000 texts."""
        stmts = self._parsed.get(sql)
        if stmts is None:
            stmts = parse(sql)
            if len(self._parsed) > 1000:
                self._parsed.clear()
            self._parsed[sql] = stmts
        return stmts

    # ------------------------------------------------------------- transactions
    def _check_open(self) -> None:
        if self.closed:
            raise Error("the database is closed")

    def begin_txn(self) -> Txn:
        """Begin a transaction: give it the next number and write a begin record (Chapter 9)."""
        with self.latch:
            self._check_open()
            txn = Txn(self._next_txn)
            self._next_txn += 1
            self.active[txn.id] = txn
            self.wal.append(txn.id, "begin")
            return txn

    def commit_txn(self, txn: Txn) -> None:
        """Commit: write a commit record and force the log (the second rule of WAL), then
        release all locks (rigorous two-phase locking; Chapter 9)."""
        with self.latch:
            self._check_open()
            self.wal.append(txn.id, "commit")
            self.wal.flush()  # the second rule of WAL: the log reaches the disk before commit
            del self.active[txn.id]
        self.locks.release_all(txn.id)

    def undo_records(self, txn: Txn, start: int = 0) -> None:
        """Undo txn.records[start:] from the last: a CLR for each insert or delete, and the indexes changed back too.
        start > 0 undoes only the statement that failed inside a transaction (Chapter 8's writes; a lock timeout
        is Chapter 9's case); the locks stay, and the transaction goes on. After a crash, nothing is undone:
        the changes in memory are lost, and recovery undoes those on disk."""
        with self.latch:
            if self.closed:
                return
            for rec in reversed(txn.records[start:]):
                if rec["type"] == "newpage":
                    continue                         # a newly allocated page stays, with no records in it
                t = self.catalog.table(rec["table"])
                clr = compensate(self.wal, t.heap, rec, txn.id)
                for ix in self.catalog.indexes_on(t.name):
                    if clr["type"] == "delete":
                        ix.tree.delete(ix.key_of(tuple(clr["before"])), tuple(clr["rid"]))
                    else:
                        ix.tree.insert(ix.key_of(tuple(clr["after"])), tuple(clr["rid"]))
            del txn.records[start:]

    def rollback_txn(self, txn: Txn) -> None:
        """Roll back: undo every change (writing CLRs), write an abort record, then release all locks. After a
        crash, only the locks are released."""
        self.undo_records(txn)
        with self.latch:
            if not self.closed:
                self.wal.append(txn.id, "abort")
            self.active.pop(txn.id, None)
        self.locks.release_all(txn.id)

    def lock(self, txn: Txn, table: str, mode: str) -> None:
        """Ask the lock manager for a table lock, outside the latch; a transaction
        chosen as the victim of a deadlock is rolled back whole (Chapter 9)."""
        try:
            self.locks.acquire(txn.id, ("table", table.lower()), mode)
        except DeadlockError:
            self.rollback_txn(txn)
            raise

    # ------------------------------------------------------------- checkpoints, crashes, closing
    def checkpoint(self, shutdown: bool = False) -> None:
        """A checkpoint (Chapter 9): force the log, write back every dirty page and fsync, then write a checkpoint
        record; when no transaction is open, the log starts again from this record. It holds the latch, so no
        statement changes pages meanwhile. shutdown=True is close's last checkpoint: the record also has
        "shutdown": true, the mark of a proper close."""
        with self.latch:
            self._check_open()
            self.wal.flush()
            self.pool.flush_all()
            self.pager.sync()
            mark = {"shutdown": True} if shutdown else {}
            rec = self.wal.append(0, "checkpoint", active=sorted(self.active), **mark)
            self.wal.flush()
            if not self.active:
                self.wal.restart_from(rec)

    def crash(self) -> None:
        """Simulate a crash (Appendix C's model of a crash): the pages in memory and the log not yet on disk are
        lost. Open Database(the same file) again afterwards; opening it recovers (Chapter 9). Does nothing after
        close() or crash()."""
        with self.latch:
            if self.closed:
                return
            self.wal.crash()
            self.pool.drop_all()
            self.pager.close(sync=False)
            self.closed = True

    def close(self) -> None:
        """Close properly: the last checkpoint is marked shutdown, so the next opening needs no recovery."""
        with self.latch:                             # so that no transaction begins between the test and the close
            if self.closed:
                return
            if self.active:
                raise TransactionError("a transaction is still open")
            self.checkpoint(shutdown=True)
            self.wal.close()
            self.pager.close()
            self.closed = True

    def _recover(self, log: list) -> dict:
        """The file was not closed properly: recover first (Chapter 9). Index pages are
        not logged and may have been written back with changes never committed, so the
        indexes are rebuilt, even when the log has no record after its checkpoint."""
        def heap_of(name):
            return self.catalog.table(name).heap
        losers = redo(log, heap_of)
        clrs = undo(log, losers, heap_of, self.wal)
        for t in self.catalog.tables.values():
            t.heap._last = None
        for ix in self.catalog.indexes.values():     # not logged: rebuild them from the heap
            root = self.build_index(self.catalog.table(ix.table), ix.positions, ix.unique)
            with self.pool.page(root) as src, self.pool.page(ix.root, dirty=True) as dst:
                dst.data[:] = src.data               # so the root keeps its page number
        self.checkpoint()
        return {"records": len(log), "losers": sorted(losers), "undone": len(clrs)}

    def _max_page_lsn(self) -> int:
        """The largest page LSN in the data file (reading each page's header when opening; not counted as reads)."""
        return max((SlottedPage(bytearray(self.pager.peek(q))).lsn for q in range(self.pager.n_pages)), default=0)

    # ------------------------------------------------------------- indexes
    def build_index(self, t, positions: list, unique: bool) -> int:
        """Build a B+ tree from the table's contents and return its root's page number: the (key, RID) pairs are
        sorted by external merge sort, then the tree is built bottom-up (Chapter 7)."""
        n = len(positions)

        def entries():
            for rid, row in t.heap.scan():
                key = tuple(row[p] for p in positions)
                if None not in key:
                    yield key + rid
        ordered = ExternalSort(lambda e: e, self.sort_memory_pages, self.pager.page_size).sort(entries())
        pairs, last = [], None
        for e in ordered:
            key = e[:n]
            if unique and key == last:
                names = ", ".join(t.schema.names[p] for p in positions)
                raise IntegrityError(f"UNIQUE constraint: {t.name} has a duplicate ({names}) = {key}")
            pairs.append((key, e[n:]))
            last = key
        return BPlusTree.build(self.pool, key_schema(t.schema, positions), pairs)

    # ------------------------------------------------------------- statistics
    def stats(self) -> dict:
        return {"page_reads": self.pager.reads, "page_writes": self.pager.writes,
                "buffer_hits": self.pool.hits, "buffer_misses": self.pool.misses,
                "wal_flushes": self.wal.flushes, "statements": self.statements}

    def reset_stats(self) -> None:
        self.pager.reads = self.pager.writes = self.pool.hits = self.pool.misses = 0
        self.wal.flushes = self.statements = 0


class Connection:
    def __init__(self, db: Database):
        self.db, self.txn = db, None

    # ------------------------------------------------------------- entry points
    def execute(self, sql: str, params=()) -> Result:
        stmts = self.db.parse(sql)
        if len(stmts) != 1:
            raise NotSupported("execute runs one statement; use executescript for several")
        return self.run(stmts[0], tuple(params))

    def executemany(self, sql: str, seq_of_params) -> Result:
        """One statement, many tuples of parameters: parsed once; without BEGIN, all in one transaction."""
        stmts = self.db.parse(sql)
        if len(stmts) != 1 or not isinstance(stmts[0], (ast.Insert, ast.Update, ast.Delete)):
            raise NotSupported("executemany takes one INSERT, UPDATE or DELETE")
        auto = self.txn is None
        if auto:
            self.begin()
        total = 0
        try:
            for params in seq_of_params:
                total += self.run(stmts[0], tuple(params)).rowcount
        except BaseException:                        # interruptions too: a transaction begun here always ends
            if auto and self.txn is not None:
                self.rollback()
            raise
        if auto:
            self.commit()
        return Result([], [], total)

    def executescript(self, sql: str) -> None:
        for stmt in self.db.parse(sql):
            self.run(stmt, ())

    def explain(self, sql: str, params=(), analyze: bool = False) -> str:
        """The query plan. With analyze=True the query also runs once, and each operator shows the rows it handed
        over."""
        stmt = self.db.parse(sql)[0]
        if not isinstance(stmt, ast.Select):
            raise NotSupported("explain takes a SELECT")
        res = self.run(stmt, tuple(params), execute=analyze)
        return res.plan.explain(analyze)

    def begin(self) -> None:
        self.db._check_open()
        if self.txn is not None:
            raise TransactionError("cannot start a transaction within a transaction")
        self.txn = self.db.begin_txn()

    def commit(self) -> None:
        self.db._check_open()
        if self.txn is None:
            raise TransactionError("cannot commit - no transaction is active")
        txn, self.txn = self.txn, None
        self.db.commit_txn(txn)

    def rollback(self) -> None:
        self.db._check_open()
        if self.txn is None:
            raise TransactionError("cannot rollback - no transaction is active")
        txn, self.txn = self.txn, None
        self.db.rollback_txn(txn)

    # ------------------------------------------------------------- dispatching
    def run(self, stmt, params: tuple, execute: bool = True) -> Result:
        db = self.db
        if db.closed:
            raise Error("the database is closed")
        n = ast.params_in(stmt)
        if len(params) != n:
            raise BindError(f"the statement has {n} parameter{'' if n == 1 else 's'} ?, "
                            f"but {len(params)} value{'' if len(params) == 1 else 's'} were given")
        params = tuple(parameter(v) for v in params)
        db.statements += 1
        if isinstance(stmt, ast.Begin):
            self.begin()
            return Result([], [])
        if isinstance(stmt, ast.Commit):
            self.commit()
            return Result([], [])
        if isinstance(stmt, ast.Rollback):
            self.rollback()
            return Result([], [])
        if isinstance(stmt, ast.Explain):
            if not isinstance(stmt.stmt, ast.Select):
                raise NotSupported("EXPLAIN takes a SELECT")
            plan = self.run(stmt.stmt, params, execute=False).plan
            return Result(["plan"], [(line,) for line in plan.explain().splitlines()], plan=plan)
        if isinstance(stmt, (ast.CreateTable, ast.CreateIndex, ast.Drop)):
            return self.ddl(stmt)

        auto = self.txn is None
        if auto:
            self.txn = db.begin_txn()
        txn, mark = self.txn, len(self.txn.records)
        try:
            for name, mode in self.tables_used(stmt):
                db.lock(txn, name, mode)             # wait for locks outside the latch
            with db.latch:
                if isinstance(stmt, ast.Select):
                    result = self.select(stmt, params, execute)
                elif isinstance(stmt, ast.Insert):
                    result = self.insert(stmt, params)
                elif isinstance(stmt, ast.Update):
                    result = self.update(stmt, params)
                else:
                    result = self.delete(stmt, params)
        except DeadlockError:
            self.txn = None                          # db.lock rolled back the whole transaction
            raise
        except BaseException:                        # failed, or interrupted (KeyboardInterrupt)
            if auto:
                self.txn = None
                db.rollback_txn(txn)
            else:                                    # in a transaction: undo this statement only
                db.undo_records(txn, mark)
            raise
        if auto:
            self.txn = None
            db.commit_txn(txn)
        return result

    def tables_used(self, stmt) -> list:
        """The tables this statement locks (Chapter 9): in the order of FROM, S for a table read, X for one written."""
        def sources(sel):
            out, s = [], sel.source
            while isinstance(s, ast.Join):
                out.append(s.right.name)
                s = s.left
            return ([s.name] if s is not None else []) + out[::-1]
        if isinstance(stmt, ast.Select):
            return [(n, S) for n in sources(stmt)]
        if isinstance(stmt, ast.Insert):
            reads = sources(stmt.query) if stmt.query else []
            return [(n, S) for n in reads if n.lower() != stmt.table.lower()] + [(stmt.table, X)]
        return [(stmt.table.name, X)]

    # ------------------------------------------------------------- DDL
    def ddl(self, stmt) -> Result:
        db = self.db
        with db.latch:                               # checked under the latch: no transaction can begin meanwhile
            if self.txn is not None or db.active:
                raise TransactionError("CREATE and DROP run only when no transaction is open")
            cat = db.catalog
            if isinstance(stmt, ast.CreateTable):
                if cat.exists(stmt.name):
                    if stmt.if_not_exists:
                        return Result([], [], 0)
                    raise BindError(f"the name {stmt.name} is already in use")
                names = [c.name.lower() for c in stmt.columns]
                if len(set(names)) != len(names):
                    raise BindError("two columns have the same name")
                for cols in [stmt.primary_key] + stmt.uniques:
                    for c in cols:
                        if c.lower() not in names:
                            raise BindError(f"the column {c} of a constraint is not in the table")
                pk = {c.lower() for c in stmt.primary_key}
                schema = Schema([Column(c.name, c.type, c.not_null or c.name.lower() in pk) for c in stmt.columns])
                t = cat.add_table(stmt.name, schema, list(stmt.primary_key), self.create_sql(stmt))
                if stmt.primary_key:
                    self.make_index(f"pk_{t.name}", t.name, stmt.primary_key, True)
                for i, cols in enumerate(stmt.uniques, start=1):
                    self.make_index(f"uq_{t.name}_{i}", t.name, cols, True)
            elif isinstance(stmt, ast.CreateIndex):
                if cat.exists(stmt.name):
                    if stmt.if_not_exists:
                        return Result([], [], 0)
                    raise BindError(f"the name {stmt.name} is already in use")
                if cat.table(stmt.table).name == SCHEMA_TABLE:
                    raise BindError("the catalog cannot have an index")
                self.make_index(stmt.name, stmt.table, stmt.columns, stmt.unique)
            else:
                exists = (stmt.name.lower() in cat.tables if stmt.kind == "TABLE"
                          else stmt.name.lower() in cat.indexes)
                if not exists:
                    if stmt.if_exists:
                        return Result([], [], 0)
                    raise BindError(f"no {'table' if stmt.kind == 'TABLE' else 'index'} {stmt.name}")
                if stmt.kind == "TABLE":
                    cat.drop_table(stmt.name)
                else:                                # the index of a PRIMARY KEY or UNIQUE stays, as in SQLite
                    ix = cat.index(stmt.name)
                    t = cat.table(ix.table)
                    owned = {f"uq_{t.name}_{j}".lower() for j in range(1, len(db.parse(t.sql)[0].uniques) + 1)}
                    if t.primary_key:
                        owned.add(f"pk_{t.name}".lower())
                    if ix.name.lower() in owned:
                        raise BindError(f"the index {ix.name} enforces a PRIMARY KEY or UNIQUE constraint of "
                                        f"{t.name} and cannot be dropped")
                    cat.drop_index(stmt.name)
            db.checkpoint()                          # DDL is not logged: a checkpoint at once
        return Result([], [], 0)

    def make_index(self, name: str, table: str, columns: list, unique: bool) -> None:
        db, t = self.db, self.db.catalog.table(table)
        positions = [column_of(t, c) for c in columns]
        sql = (f"CREATE {'UNIQUE ' if unique else ''}INDEX {ast.ident(name)} ON {ast.ident(t.name)} "
               f"({', '.join(ast.ident(c) for c in columns)})")
        root = db.build_index(t, positions, unique)
        db.catalog.add_index(name, t.name, list(columns), unique, sql, root)

    @staticmethod
    def create_sql(stmt) -> str:
        cols = []
        for c in stmt.columns:
            cols.append(f"{ast.ident(c.name)} {c.type}" + (" NOT NULL" if c.not_null else "")
                        + (" UNIQUE" if c.unique else ""))
        if stmt.primary_key:
            cols.append(f"PRIMARY KEY ({', '.join(ast.ident(c) for c in stmt.primary_key)})")
        for u in stmt.uniques[len([c for c in stmt.columns if c.unique]):]:
            cols.append(f"UNIQUE ({', '.join(ast.ident(c) for c in u)})")
        return f"CREATE TABLE {ast.ident(stmt.name)} ({', '.join(cols)})"

    # ------------------------------------------------------------- SELECT
    def planner(self, params) -> Planner:
        return Planner(self.db.catalog, params, self.db.sort_memory_pages, self.db.pager.page_size)

    def select(self, stmt, params, execute: bool = True) -> Result:
        q = bind_select(stmt, self.db.catalog)
        plan = self.planner(params).plan(q)
        rows = list(plan.root) if execute else []
        return Result(plan.columns, rows, len(rows), plan)

    # ------------------------------------------------------------- INSERT, UPDATE, DELETE
    def writable(self, name: str):
        t = self.db.catalog.table(name)
        if t.name == SCHEMA_TABLE:
            raise BindError("the catalog cannot be changed directly")
        return t

    def insert(self, stmt, params) -> Result:
        t = self.writable(stmt.table)
        names = stmt.columns or t.schema.names
        positions = [column_of(t, n) for n in names]
        if len(set(positions)) != len(positions):
            raise BindError("INSERT lists a column twice")
        if stmt.rows is not None:
            empty = Scope([])

            def value(e):
                if isinstance(e, ast.Param) and e.index < len(params):
                    return params[e.index]           # the commonest case, a parameter: take its value
                if isinstance(e, ast.Lit):
                    return e.value
                return compile_expr(bind_expr(e, empty), lambda x: None, params)(())
            rows = [[value(e) for e in row] for row in stmt.rows]
        else:
            rows = self.select(stmt.query, params).rows
        for values in rows:
            if len(values) != len(positions):
                raise BindError(f"INSERT has {len(positions)} columns, but a row has {len(values)} values")
            full = [None] * len(t.schema)
            for p, v in zip(positions, values):
                full[p] = v
            self.insert_row(t, t.schema.check(tuple(full)))
        return Result([], [], len(rows))

    def insert_row(self, t, row: tuple):
        indexes = self.db.catalog.indexes_on(t.name)
        for ix in indexes:
            self.check_unique(t, ix, row)
        rid = t.heap.insert(row, self.txn)
        for ix in indexes:
            ix.tree.insert(ix.key_of(row), rid)
        return rid

    @staticmethod
    def check_unique(t, ix, row: tuple, rid=None) -> None:
        if not ix.unique:
            return
        key = ix.key_of(row)
        if None not in key and any(r != rid for r in ix.tree.search(key)):
            what = "PRIMARY KEY" if ix.name == f"pk_{t.name}" else "UNIQUE"
            raise IntegrityError(f"{what} constraint: {t.name} already has a row with {', '.join(ix.columns)} = "
                                 f"{key[0] if len(key) == 1 else key}")

    def targets(self, ref: ast.TableRef, where, params):
        """The rows UPDATE or DELETE changes, [(rid, row)]: all found before any is changed, so that no changed
        row is found again (the Halloween problem, Chapter 8)."""
        t = self.writable(ref.name)
        rel = Rel(t.name, t, ref.indexed_by, ref.not_indexed)
        if ref.indexed_by:
            ix = self.db.catalog.index(ref.indexed_by)
            if ix.table.lower() != t.name.lower():
                raise BindError(f"{ix.name} is not an index of the table {t.name}")
        scope = Scope([rel])
        conds = [bind_expr(c, scope) for c in conjuncts(where)]
        planner = self.planner(params)
        everything = {(0, j) for j in range(len(t.schema))}
        op, rest, _ = planner.scan(0, rel, conds, everything)
        check = planner.compile_all(rest, op.columns) if rest else None
        return t, scope, [(rid, row) for rid, row in op.with_rids() if check is None or truth(check(row)) == 1]

    def update(self, stmt, params) -> Result:
        t, scope, found = self.targets(stmt.table, stmt.where, params)
        sets = []
        for name, e in stmt.assignments:
            sets.append((column_of(t, name), compile_expr(bind_expr(e, scope), resolver(
                [(0, j) for j in range(len(t.schema))]), params)))
        indexes = self.db.catalog.indexes_on(t.name)
        for rid, old in found:
            new = list(old)
            for p, f in sets:
                new[p] = f(old)
            new = t.schema.check(tuple(new))
            for ix in indexes:
                if ix.key_of(new) != ix.key_of(old):
                    self.check_unique(t, ix, new, rid)
            new_rid = t.heap.update(rid, new, self.txn)
            for ix in indexes:
                ix.tree.delete(ix.key_of(old), rid)
                ix.tree.insert(ix.key_of(new), new_rid)
        return Result([], [], len(found))

    def delete(self, stmt, params) -> Result:
        t, _, found = self.targets(stmt.table, stmt.where, params)
        indexes = self.db.catalog.indexes_on(t.name)
        for rid, old in found:
            t.heap.delete(rid, self.txn)
            for ix in indexes:
                ix.tree.delete(ix.key_of(old), rid)
        return Result([], [], len(found))
