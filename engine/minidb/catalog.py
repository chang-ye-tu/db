"""The catalog: which tables and indexes exist, their columns, and the page where each one's data begins.

Like SQLite's sqlite_schema, the catalog is itself a table, minidb_schema, kept in the heap file that begins
at page 0, so SELECT * FROM minidb_schema shows it. Each row is a table or an index:

    type      'table' or 'index'
    name      its name
    tbl_name  for an index, its table; for a table, the table itself
    rootpage  a table: the first page of its heap file; an index: the root of its B+ tree (fixed once made)
    sql       the CREATE statement that made it (for people to read)
    info      the columns and constraints (JSON, for the engine)

Inputs: the names, columns and constraints that Database passes from a CREATE or DROP statement the binder has
checked. Names of tables and indexes are strings that share one namespace and are compared without regard to
case; a name not found, or used twice, raises BindError.
"""

import json
from dataclasses import dataclass, field

from .btree import BPlusTree
from .errors import BindError
from .heap import HeapFile
from .record import Column, Schema

SCHEMA_TABLE = "minidb_schema"
SCHEMA_SCHEMA = Schema([Column("type", "TEXT", True), Column("name", "TEXT", True),
                        Column("tbl_name", "TEXT", True), Column("rootpage", "INTEGER", True),
                        Column("sql", "TEXT"), Column("info", "TEXT")])


@dataclass(eq=False)
class TableInfo:
    name: str
    schema: Schema
    first_page: int
    primary_key: list = field(default_factory=list)
    sql: str = ""
    heap: HeapFile | None = field(default=None, repr=False)
    rid: tuple | None = field(default=None, repr=False)     # its RID in minidb_schema


@dataclass(eq=False)
class IndexInfo:
    name: str
    table: str
    columns: list
    unique: bool
    root: int
    sql: str = ""
    positions: list = field(default_factory=list)          # the positions of the key's columns in the table
    tree: BPlusTree | None = field(default=None, repr=False)
    rid: tuple | None = field(default=None, repr=False)

    def key_of(self, row: tuple) -> tuple:
        """The key of a row in this index."""
        return tuple(row[p] for p in self.positions)


def key_schema(schema: Schema, positions: list) -> Schema:
    """The Schema of an index key: the table's columns at positions (keys hold no NULL, so NOT NULL is not kept)."""
    return Schema([Column(schema.columns[p].name, schema.columns[p].type) for p in positions])


class Catalog:
    def __init__(self, pool, wal=None):
        self.pool, self.wal = pool, wal
        if pool.pager.n_pages == 0:                  # a new database: page 0 is the catalog's first page
            assert HeapFile.create(pool) == 0
        self.heap = HeapFile(pool, 0, SCHEMA_SCHEMA, SCHEMA_TABLE)
        self.tables: dict[str, TableInfo] = {}
        self.indexes: dict[str, IndexInfo] = {}
        self.load()

    def load(self) -> None:
        """Read minidb_schema and rebuild the catalog in memory."""
        self.tables.clear()
        self.indexes.clear()
        self.tables[SCHEMA_TABLE] = TableInfo(SCHEMA_TABLE, SCHEMA_SCHEMA, 0, heap=self.heap)
        rows = list(self.heap.scan())
        for rid, (kind, name, tbl, root, sql, info) in rows:
            if kind == "table":
                d = json.loads(info)
                t = TableInfo(name, Schema.from_list(d["columns"]), root, d["primary_key"], sql, rid=rid)
                t.heap = HeapFile(self.pool, root, t.schema, name, self.wal)
                self.tables[name.lower()] = t
        for rid, (kind, name, tbl, root, sql, info) in rows:
            if kind == "index":
                d = json.loads(info)
                self._attach(IndexInfo(name, tbl, d["columns"], d["unique"], root, sql, rid=rid))

    def _attach(self, ix: IndexInfo) -> None:
        t = self.table(ix.table)
        ix.positions = [t.schema.index_of(c) for c in ix.columns]
        ix.tree = BPlusTree(self.pool, ix.root, key_schema(t.schema, ix.positions))
        self.indexes[ix.name.lower()] = ix

    # ------------------------------------------------------------- lookups
    def table(self, name: str) -> TableInfo:
        t = self.tables.get(name.lower())
        if t is None:
            raise BindError(f"no table {name}")
        return t

    def index(self, name: str) -> IndexInfo:
        ix = self.indexes.get(name.lower())
        if ix is None:
            raise BindError(f"no index {name}")
        return ix

    def indexes_on(self, table: str) -> list[IndexInfo]:
        return [ix for ix in self.indexes.values() if ix.table.lower() == table.lower()]

    def exists(self, name: str) -> bool:
        return name.lower() in self.tables or name.lower() in self.indexes

    # ------------------------------------------------------------- changes (DDL)
    def add_table(self, name: str, schema: Schema, primary_key: list, sql: str) -> TableInfo:
        if self.exists(name):
            raise BindError(f"the name {name} is already in use")
        first = HeapFile.create(self.pool)
        info = json.dumps({"columns": schema.to_list(), "primary_key": primary_key}, ensure_ascii=False)
        rid = self.heap.insert(("table", name, name, first, sql, info))
        t = TableInfo(name, schema, first, primary_key, sql, rid=rid)
        t.heap = HeapFile(self.pool, first, schema, name, self.wal)
        self.tables[name.lower()] = t
        return t

    def add_index(self, name: str, table: str, columns: list, unique: bool, sql: str, root: int) -> IndexInfo:
        if self.exists(name):
            raise BindError(f"the name {name} is already in use")
        t = self.table(table)
        info = json.dumps({"columns": columns, "unique": unique}, ensure_ascii=False)
        rid = self.heap.insert(("index", name, t.name, root, sql, info))
        ix = IndexInfo(name, t.name, columns, unique, root, sql, rid=rid)
        self._attach(ix)
        return ix

    def drop_table(self, name: str) -> None:
        t = self.table(name)
        if t.name == SCHEMA_TABLE:
            raise BindError("the catalog cannot be dropped")
        for ix in self.indexes_on(t.name):
            self.drop_index(ix.name)
        self.heap.delete(t.rid)                      # the data pages are not reused: the file does not shrink (Chapter 6)
        del self.tables[t.name.lower()]

    def drop_index(self, name: str) -> None:
        ix = self.index(name)
        self.heap.delete(ix.rid)
        del self.indexes[ix.name.lower()]
