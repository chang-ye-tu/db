"""The abstract syntax tree (AST): the structure of a statement's meaning, without the punctuation and the
details of the grammar that the parse tree keeps (Chapter 8 compares the two).

The nodes of expressions are frozen dataclasses, so they can be keys of a dict: GROUP BY and the aggregates
need to recognize "the same expression". The nodes of statements are ordinary dataclasses. This module also
prints an AST back as SQL (sql, to_sql) and as relational algebra (to_ra).

Printing back: sql(e) is SQL text for any expression node, and to_sql(s) for a Select. Parsing the printed
text gives an AST equal to the original one when its constants are integers within 64 bits, finite reals and
strings, its operators the binary ones folded by the parser and the expression within the parser's depth
and recursion limits (Chapter 8 proves the result for these expressions). Other ASTs print too,
but may come back different: the real 1e999 prints as inf, which is read as a column name; x IS NULL comes
back as a Unary node, though it may have been built as a BinOp.
"""

import re
from dataclasses import dataclass, field, fields, is_dataclass

from .sqlite_parser.SQLiteLexer import SQLiteLexer


# ---------------------------------------------------------------- expressions
@dataclass(frozen=True)
class Col:                        # a column not yet resolved: name or table.name
    table: str | None
    name: str
    quoted: bool = field(default=False, compare=False)   # quoted unqualified name, ignored by == and hash


@dataclass(frozen=True)
class ColRef:                     # a column the binder resolved: column col of item rel of FROM
    rel: int
    col: int
    label: str


@dataclass(frozen=True, eq=False)
class Lit:
    value: object                 # int | float | str | None

    # a constant equals another only with the same type and the same written value: 2 and 2.0, and 0.0 and
    # -0.0, are different constants (y / 2 and y / 2.0; y * 0.0 and y * -0.0)
    def __eq__(self, other):
        return isinstance(other, Lit) and (type(self.value), repr(self.value)) == (type(other.value), repr(other.value))

    def __hash__(self):
        return hash((type(self.value), repr(self.value)))


@dataclass(frozen=True)
class Param:                      # the parameter ?, given its value when the statement runs (Chapter 5)
    index: int


@dataclass(frozen=True)
class Star:
    table: str | None = None


@dataclass(frozen=True)
class Func:
    name: str
    args: tuple
    distinct: bool = False


@dataclass(frozen=True)
class BinOp:
    op: str
    left: object
    right: object                 # BETWEEN: (low, high); IN: (value, ...)


@dataclass(frozen=True)
class Unary:
    op: str                       # '-', '+', 'NOT', 'IS NULL', 'IS NOT NULL'
    operand: object


@dataclass(frozen=True)
class Case:
    whens: tuple                  # ((condition, result), ...)
    default: object | None


EXPRESSIONS = (Col, ColRef, Lit, Param, Star, Func, BinOp, Unary, Case)
AGGREGATES = {"COUNT", "SUM", "AVG", "MIN", "MAX"}


def is_aggregate(e) -> bool:
    """Is e a call of an aggregate? MIN and MAX with two or more arguments are scalar functions (as in SQLite)."""
    return (isinstance(e, Func) and e.name in AGGREGATES
            and (e.name not in ("MIN", "MAX") or len(e.args) == 1))


# ---------------------------------------------------------------- SELECT
@dataclass
class TableRef:
    name: str
    alias: str | None = None
    indexed_by: str | None = None  # SQLite's INDEXED BY: use this index
    not_indexed: bool = False      # SQLite's NOT INDEXED: use no index


@dataclass
class Join:
    kind: str                     # 'INNER' | 'LEFT' | 'CROSS'
    left: object
    right: object
    on: object | None = None


@dataclass
class Item:
    expr: object
    alias: str | None = None


@dataclass
class Order:
    expr: object
    desc: bool = False


@dataclass
class Select:
    items: list
    source: object | None
    where: object | None = None
    group_by: list = field(default_factory=list)
    having: object | None = None
    order_by: list = field(default_factory=list)
    limit: object | None = None
    offset: object | None = None
    distinct: bool = False


# ---------------------------------------------------------------- other statements
@dataclass
class ColumnDef:
    name: str
    type: str                     # 'INTEGER' | 'REAL' | 'TEXT'
    not_null: bool = False
    primary_key: bool = False
    unique: bool = False


@dataclass
class CreateTable:
    name: str
    columns: list
    primary_key: list = field(default_factory=list)   # column names
    uniques: list = field(default_factory=list)       # [[column name, ...], ...]
    if_not_exists: bool = False


@dataclass
class CreateIndex:
    name: str
    table: str
    columns: list
    unique: bool = False
    if_not_exists: bool = False


@dataclass
class Drop:
    kind: str                     # 'TABLE' | 'INDEX'
    name: str
    if_exists: bool = False


@dataclass
class Insert:
    table: str
    columns: list | None
    rows: list | None = None      # the rows of VALUES: [expression, ...]
    query: Select | None = None   # INSERT ... SELECT


@dataclass
class Update:
    table: TableRef
    assignments: list             # [(column name, expression), ...]
    where: object | None = None


@dataclass
class Delete:
    table: TableRef
    where: object | None = None


@dataclass
class Begin:
    pass


@dataclass
class Commit:
    pass


@dataclass
class Rollback:
    pass


@dataclass
class Explain:
    stmt: object


# ---------------------------------------------------------------- walking an AST
def children(e) -> list:
    """The direct subexpressions of an expression."""
    if isinstance(e, Func):
        return list(e.args)
    if isinstance(e, BinOp):
        right = list(e.right) if isinstance(e.right, tuple) else [e.right]
        return [e.left] + right
    if isinstance(e, Unary):
        return [e.operand]
    if isinstance(e, Case):
        return [x for pair in e.whens for x in pair] + ([e.default] if e.default is not None else [])
    return []


def expressions_in(node) -> list:
    """The outermost expressions in a statement (or in any node), in the order of its fields."""
    if isinstance(node, EXPRESSIONS):
        return [node]
    if is_dataclass(node):
        return [e for f in fields(node) for e in expressions_in(getattr(node, f.name))]
    if isinstance(node, (list, tuple)):
        return [e for x in node for e in expressions_in(x)]
    return []


def nodes_of(e) -> list:
    """Every node of an expression tree. It keeps its own stack, so a deep tree needs no deep recursion."""
    out, stack = [], [e]
    while stack:
        node = stack.pop()
        out.append(node)
        stack.extend(children(node))
    return out


def depth(e) -> int:
    """The height of an expression tree, a leaf having height 1 (SQLite's "depth" of an expression)."""
    best, stack = 0, [(e, 1)]
    while stack:
        node, d = stack.pop()
        best = max(best, d)
        stack.extend((c, d + 1) for c in children(node))
    return best


def params_in(stmt) -> int:
    """The number of parameters ? in a statement; the parser numbers them 0, 1, ... in order."""
    return sum(isinstance(n, Param) for e in expressions_in(stmt) for n in nodes_of(e))


def aggregates_in(e, found: list) -> list:
    """The calls of aggregates in an expression, in order of appearance and without repeats."""
    if is_aggregate(e):
        if e not in found:
            found.append(e)
        return found
    for part in children(e):
        aggregates_in(part, found)
    return found


# ---------------------------------------------------------------- printing back as SQL
# The keywords: the tokens that the grammar's lexer rules spell as one word (ABORT_ : 'ABORT'; and so on), 153 in
# all: SQLite's 147 keywords ("SQLite Keywords") and TRUE, FALSE, ROWID, STORED, STRICT, WITHIN.
KEYWORDS = frozenset(s.strip("'") for s in SQLiteLexer.literalNames if re.fullmatch(r"'[A-Z_]+'", s))


def ident(name: str) -> str:
    """A name as SQL: in double quotes, with each double quote written twice, when it is a keyword (in any case)
    or not an ordinary name."""
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) and name.upper() not in KEYWORDS:
        return name
    return '"' + name.replace('"', '""') + '"'


PREC = {"OR": 1, "AND": 2, "NOT": 3, "=": 4, "<>": 4, "!=": 4, "IS": 4, "IS NOT": 4,
        "<": 5, "<=": 5, ">": 5, ">=": 5, "+": 6, "-": 6, "*": 7, "/": 7, "%": 7, "||": 8}


def literal(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, str):
        return "'" + v.replace("'", "''") + "'"
    return repr(v)


def sql(e, parent: int = 0) -> str:
    """An expression as SQL text, with parentheses only where the precedences need them."""
    if isinstance(e, Col):
        name = '"' + e.name.replace('"', '""') + '"' if e.quoted else ident(e.name)
        return f"{ident(e.table)}.{name}" if e.table is not None else name
    if isinstance(e, ColRef):
        return e.label
    if isinstance(e, Star):
        return f"{ident(e.table)}.*" if e.table is not None else "*"
    if isinstance(e, Lit):
        return literal(e.value)
    if isinstance(e, Param):
        return "?"
    if isinstance(e, Func):
        if e.name == "CAST":
            return f"CAST({sql(e.args[0])} AS {e.args[1].value})"
        return f"{e.name}({'DISTINCT ' if e.distinct else ''}{', '.join(sql(a) for a in e.args)})"
    if isinstance(e, Case):
        w = " ".join(f"WHEN {sql(c)} THEN {sql(v)}" for c, v in e.whens)
        return f"CASE {w}{' ELSE ' + sql(e.default) if e.default is not None else ''} END"
    if isinstance(e, Unary):
        if e.op in ("IS NULL", "IS NOT NULL"):
            s = f"{sql(e.operand, 4)} {e.op}"
            return f"({s})" if 4 < parent else s
        p = 3 if e.op == "NOT" else 9
        inner = sql(e.operand, p)
        s = f"NOT {inner}" if e.op == "NOT" else f"{e.op}{' ' if inner[:1] in '-+' else ''}{inner}"
        return f"({s})" if p < parent else s       # "- -1", not "--1": -- starts a comment
    if isinstance(e, BinOp):
        if e.op.endswith("BETWEEN"):
            s, p = f"{sql(e.left, 5)} {e.op} {sql(e.right[0], 5)} AND {sql(e.right[1], 5)}", 4
        elif e.op.endswith("IN"):
            s, p = f"{sql(e.left, 5)} {e.op} ({', '.join(sql(v) for v in e.right)})", 4
        else:
            p = PREC.get(e.op, 4)
            s = f"{sql(e.left, p)} {e.op} {sql(e.right, p + 1)}"
        return f"({s})" if p < parent else s
    raise TypeError(f"not an expression: {e!r}")


def source_sql(s) -> str:
    if isinstance(s, TableRef):
        hint = (f" INDEXED BY {ident(s.indexed_by)}" if s.indexed_by is not None
                else " NOT INDEXED" if s.not_indexed else "")
        return ident(s.name) + (f" AS {ident(s.alias)}" if s.alias is not None else "") + hint
    j = {"INNER": "JOIN", "LEFT": "LEFT JOIN", "CROSS": "CROSS JOIN"}[s.kind]
    return f"{source_sql(s.left)} {j} {source_sql(s.right)}" + (f" ON {sql(s.on)}" if s.on is not None else "")


def to_sql(sel: Select) -> str:
    """A SELECT's AST as SQL text (to check that the AST keeps the meaning of the statement)."""
    out = "SELECT " + ("DISTINCT " if sel.distinct else "")
    out += ", ".join(sql(i.expr) + (f" AS {ident(i.alias)}" if i.alias is not None else "") for i in sel.items)
    if sel.source:
        out += " FROM " + source_sql(sel.source)
    if sel.where is not None:
        out += " WHERE " + sql(sel.where)
    if sel.group_by:
        out += " GROUP BY " + ", ".join(sql(g) for g in sel.group_by)
    if sel.having is not None:
        out += " HAVING " + sql(sel.having)
    if sel.order_by:
        out += " ORDER BY " + ", ".join(sql(o.expr) + (" DESC" if o.desc else "") for o in sel.order_by)
    if sel.limit is not None:
        first = [n.index for n in nodes_of(sel.limit) if isinstance(n, Param)]
        other = [n.index for n in nodes_of(sel.offset) if isinstance(n, Param)] if sel.offset is not None else []
        if first and other and min(other) < min(first):     # LIMIT m, n: the ? of the offset come first
            out += f" LIMIT {sql(sel.offset)}, {sql(sel.limit)}"
        else:
            out += " LIMIT " + sql(sel.limit) + (f" OFFSET {sql(sel.offset)}" if sel.offset is not None else "")
    return out


# ---------------------------------------------------------------- relational algebra
def to_ra(sel: Select):
    """A SELECT's AST as a tree of relational algebra operators, (label, [subtree, ...]).
    The logical order: FROM (⋈), WHERE (σ), GROUP BY (γ), HAVING (σ), ORDER BY (τ), SELECT (π), LIMIT;
    with DISTINCT, project and remove duplicates first, then sort (the meaning of a SELECT block, Chapter 3)."""
    def src(s):
        if isinstance(s, TableRef):
            return (s.name + (f" AS {s.alias}" if s.alias else ""), [])
        sym = {"INNER": "⋈", "LEFT": "⟕", "CROSS": "×"}[s.kind]
        return (sym + (f"[{sql(s.on)}]" if s.on is not None else ""), [src(s.left), src(s.right)])

    node = src(sel.source) if sel.source else ("(one row)", [])
    if sel.where is not None:
        node = (f"σ[{sql(sel.where)}]", [node])
    aggs = []
    for e in [i.expr for i in sel.items] + [sel.having] + [o.expr for o in sel.order_by]:
        if e is not None:
            aggregates_in(e, aggs)
    if sel.group_by or aggs:
        node = (f"γ[{', '.join(sql(g) for g in sel.group_by)}; {', '.join(sql(a) for a in aggs)}]", [node])
    if sel.having is not None:
        node = (f"σ[{sql(sel.having)}]", [node])
    proj = ", ".join(sql(i.expr) + (f"→{i.alias}" if i.alias else "") for i in sel.items)
    tau = f"τ[{', '.join(sql(o.expr) + (' DESC' if o.desc else '') for o in sel.order_by)}]"
    if sel.distinct:                                 # τ(δ(π(T)))
        node = (f"δ π[{proj}]", [node])
        if sel.order_by:
            node = (tau, [node])
    else:                                            # sort first, then project row by row
        if sel.order_by:
            node = (tau, [node])
        node = (f"π[{proj}]", [node])
    if sel.limit is not None:
        node = (f"limit[{sql(sel.limit)}" + (f" offset {sql(sel.offset)}" if sel.offset is not None else "") + "]",
                [node])
    return node


def ra_lines(node, prefix: str = "", last: bool = True, top: bool = True) -> list[str]:
    """An operator tree drawn as lines of text."""
    label, kids = node
    out = [label if top else prefix + ("└─ " if last else "├─ ") + label]
    ext = "" if top else prefix + ("   " if last else "│  ")
    for k, kid in enumerate(kids):
        out += ra_lines(kid, ext, k == len(kids) - 1, False)
    return out
