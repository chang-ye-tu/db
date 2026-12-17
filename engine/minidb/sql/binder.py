"""The binder: it matches the names in an AST with the tables and columns of the catalog, and checks their use.

Chapter 8's section on names and the logical plan. The binder does three things:
  1. It resolves names: a column reference Col(table, column) becomes ColRef(item of FROM, column), or raises
     BindError when no item or more than one has the name.
  2. It expands *; ORDER BY and GROUP BY may name an output column by its alias or its position (ORDER BY 2).
  3. It checks grouping: with GROUP BY or an aggregate, every column that SELECT, HAVING or ORDER BY uses
     outside an aggregate must lie in a grouping expression. That is the rule of the SQL standard (PostgreSQL
     also accepts the other columns of a table grouped by its primary key); SQLite is looser and takes the
     value of some row of the group.
Its result, a Query, lists the parts of the SELECT block in the order of their meaning (Chapter 3): the logical
plan.

Where the binder is stricter than SQLite, as PostgreSQL is (each raises BindError):
  * the ON of item k of FROM sees only the first k items; SQLite's ON of an inner join sees them all;
  * WHERE and HAVING see the input columns only, not the aliases of SELECT, which SQLite's see;
  * a name in double quotes is always a name; SQLite takes an unknown one as a string;
  * the grouping check above, and SELECT DISTINCT orders only by expressions of its select list.
USING (a) is read as ON left.a = right.a, so unlike SQLite and the standard, * lists the column a of both
tables, and a without a table name is ambiguous.

Inputs: an AST from parser.py, which has already refused with NotSupported what lies outside the engine's
subset of SQL (except functions, which expr.py checks), and the catalog of the database the statement runs
on. Names of tables, aliases and columns are compared without regard to case. A name not found or found
twice, and a use the checks above refuse, raise BindError; a join in parentheses in FROM, which the grammar
accepts, raises NotSupported.
"""

from dataclasses import dataclass, replace

from ..catalog import Catalog, TableInfo
from ..errors import BindError, NotSupported
from .ast import (BinOp, Case, Col, ColRef, Func, Join, Lit, Param, Select, Star, TableRef, Unary,
                  aggregates_in, children, sql)
from .expr import check_function, is_aggregate


@dataclass
class Rel:
    """An item of FROM: a table under its alias."""
    alias: str
    table: TableInfo
    indexed_by: str | None = None
    not_indexed: bool = False


@dataclass
class Query:
    rels: list            # [Rel, ...], in the order of FROM
    joins: list           # joins[i] for i >= 1: (kind, conjuncts of ON), how item i joins the items before it
    where: list           # the conjuncts of WHERE: its parts joined by AND
    group_by: list
    aggregates: list      # the aggregates used, without repeats
    having: object | None
    items: list           # [(expression, output name), ...]
    order_by: list        # [(expression, DESC or not), ...]
    distinct: bool = False
    limit: object | None = None
    offset: object | None = None

    @property
    def grouped(self) -> bool:
        return bool(self.group_by or self.aggregates)


def conjuncts(e) -> list:
    """a AND b AND c -> [a, b, c]."""
    if e is None:
        return []
    if isinstance(e, BinOp) and e.op == "AND":
        return conjuncts(e.left) + conjuncts(e.right)
    return [e]


class Scope:
    """The scope of name resolution: the items of FROM in sight."""

    def __init__(self, rels: list):
        self.rels = rels

    def has(self, name: str) -> bool:
        """Does some item in sight have a column called name?"""
        return any(name.lower() in (n.lower() for n in r.table.schema.names) for r in self.rels)

    def resolve(self, col: Col) -> ColRef:
        """Col(table, column) -> ColRef(item, column). Without a table name, exactly
        one item in sight may have a column of that name. Names are compared without
        regard to case."""
        if col.table is not None and not any(r.alias.lower() == col.table.lower()
                                             for r in self.rels):
            raise BindError(f"no table or alias {col.table}")
        found = []
        for i, r in enumerate(self.rels):
            if col.table is not None and r.alias.lower() != col.table.lower():
                continue
            names = [n.lower() for n in r.table.schema.names]
            if col.name.lower() in names:
                j = names.index(col.name.lower())
                label = (f"{r.alias}.{r.table.schema.names[j]}" if len(self.rels) > 1
                         else r.table.schema.names[j])
                found.append(ColRef(i, j, label))
        if not found:
            hint = (" (double quotes make a name; a string takes single quotes)"
                    if col.quoted else "")
            raise BindError(f"no column {sql(col)}{hint}")
        if len(found) > 1:
            raise BindError(f"the column {col.name} is ambiguous: "
                            f"{', '.join(r.label for r in found)} all have it; "
                            f"write table.{col.name}")
        return found[0]


def bind_expr(e, scope: Scope, allow_aggregates: bool = False):
    """An expression with its names replaced by ColRefs; the use of functions and aggregates is checked."""
    if isinstance(e, Col):
        return scope.resolve(e)
    if isinstance(e, (Lit, Param, ColRef)):
        return e
    if isinstance(e, Star):
        raise BindError("* is allowed only in the SELECT list and in COUNT(*)")
    if isinstance(e, Func):
        check_function(e)
        if is_aggregate(e):
            if not allow_aggregates:
                raise BindError(f"the aggregate {sql(e)} is not allowed here (in WHERE, GROUP BY or ON; "
                                "a condition on groups goes in HAVING)")
            if isinstance(e.args[0], Star):
                if e.name != "COUNT" or e.distinct:
                    raise BindError(f"{e.name}(*) is not allowed")
                return e
            arg = bind_expr(e.args[0], scope)        # no aggregate inside an aggregate
            return replace(e, args=(arg,))
        if e.name == "CAST":
            return replace(e, args=(bind_expr(e.args[0], scope, allow_aggregates), e.args[1]))
        return replace(e, args=tuple(bind_expr(a, scope, allow_aggregates) for a in e.args))
    if isinstance(e, BinOp):
        right = (tuple(bind_expr(x, scope, allow_aggregates) for x in e.right) if isinstance(e.right, tuple)
                 else bind_expr(e.right, scope, allow_aggregates))
        return replace(e, left=bind_expr(e.left, scope, allow_aggregates), right=right)
    if isinstance(e, Unary):
        return replace(e, operand=bind_expr(e.operand, scope, allow_aggregates))
    if isinstance(e, Case):
        whens = tuple((bind_expr(w, scope, allow_aggregates), bind_expr(v, scope, allow_aggregates))
                      for w, v in e.whens)
        default = bind_expr(e.default, scope, allow_aggregates) if e.default is not None else None
        return Case(whens, default)
    raise NotSupported(f"unsupported expression {e!r}")


def check_grouped(e, group_by: list) -> None:
    """With grouping: every column of e outside an aggregate must lie inside some
    grouping expression."""
    if e in group_by or is_aggregate(e):
        return
    if isinstance(e, ColRef):
        raise BindError(f"the column {e.label} must appear in GROUP BY "
                        "or be used in an aggregate")
    for part in children(e):
        check_grouped(part, group_by)


def bind_select(sel: Select, catalog: Catalog) -> Query:
    rels, joins = [], [None]
    for i, (kind, ref) in enumerate(_flatten(sel.source)):
        t = catalog.table(ref.name)
        alias = ref.alias if ref.alias is not None else t.name
        if any(r.alias.lower() == alias.lower() for r in rels):
            raise BindError(f"the table name or alias {alias} appears twice in FROM")
        if ref.indexed_by is not None:
            ix = catalog.index(ref.indexed_by)
            if ix.table.lower() != t.name.lower():
                raise BindError(f"{ix.name} is not an index of the table {t.name}")
        rels.append(Rel(alias, t, ref.indexed_by, ref.not_indexed))
        if i > 0:
            on = kind[1]
            joins.append((kind[0], [bind_expr(c, Scope(rels)) for c in conjuncts(on)]))
    scope = Scope(rels)

    items, aliases = [], []                          # aliases[k]: the alias of output item k, beside items
    for it in sel.items:
        if isinstance(it.expr, Star):
            chosen = [(i, r) for i, r in enumerate(rels)
                      if it.expr.table is None or r.alias.lower() == it.expr.table.lower()]
            if not chosen:
                raise BindError("SELECT * needs FROM" if not rels else f"no table or alias {it.expr.table}")
            for i, r in chosen:
                for j, name in enumerate(r.table.schema.names):
                    label = f"{r.alias}.{name}" if len(rels) > 1 else name
                    items.append((ColRef(i, j, label), name))
                    aliases.append(None)             # the items * expands to have no alias
            continue
        e = bind_expr(it.expr, scope, allow_aggregates=True)
        name = it.alias if it.alias is not None else (it.expr.name if isinstance(it.expr, Col) else sql(it.expr))
        items.append((e, name))
        aliases.append(it.alias)

    def output_ref(e):
        """The position or the alias of an output column in ORDER BY or GROUP BY -> that column's expression;
        None for anything else, which is resolved as usual."""
        if isinstance(e, Lit) and isinstance(e.value, int):
            if not 1 <= e.value <= len(items):
                raise BindError(f"the position {e.value} is outside the SELECT list (1 to {len(items)})")
            return items[e.value - 1][0]
        if isinstance(e, Col) and e.table is None:
            aliased = [x for x, alias in zip(items, aliases)
                       if alias is not None and alias.lower() == e.name.lower()]
            if aliased:
                return aliased[0][0]
        return None

    def no_alias(e, clause: str, allow_aggregates: bool = False):
        """WHERE and HAVING see the input columns only, not the aliases of the output (the standard and
        PostgreSQL; SQLite sees them): when a name is not found and is an alias, the message says to write
        the expression it stands for."""
        try:
            return bind_expr(e, scope, allow_aggregates)
        except BindError:
            for c in _bare_columns(e):
                named = [it.expr for it in sel.items
                         if it.alias is not None and it.alias.lower() == c.name.lower()]
                if named and not scope.has(c.name):
                    raise BindError(f"{clause} cannot use the alias {c.name} of SELECT (nor can PostgreSQL's): "
                                    f"write the expression it stands for, {sql(named[0])}") from None
            raise

    where = [no_alias(c, "WHERE") for c in conjuncts(sel.where)]
    group_by = []
    for g in sel.group_by:                           # a name of both an alias and an input column: the column
        e = None if isinstance(g, Col) and g.table is None and scope.has(g.name) else output_ref(g)
        if e is None:
            e = bind_expr(g, scope)
        if aggregates_in(e, []):
            raise BindError("GROUP BY cannot use an aggregate")
        group_by.append(e)
    having = no_alias(sel.having, "HAVING", allow_aggregates=True) if sel.having is not None else None
    order_by = []
    for o in sel.order_by:
        e = output_ref(o.expr)
        order_by.append((e if e is not None else bind_expr(o.expr, scope, allow_aggregates=True), o.desc))

    aggs = []
    for e in [e for e, _ in items] + [having] + [e for e, _ in order_by]:
        if e is not None:
            aggregates_in(e, aggs)
    if having is not None and not (group_by or aggs):
        raise BindError("HAVING needs GROUP BY or an aggregate")
    if group_by or aggs:
        for e in [e for e, _ in items] + [having] + [e for e, _ in order_by]:
            if e is not None:
                check_grouped(e, group_by)
    if sel.distinct:
        for e, _ in order_by:
            if e not in [x for x, _ in items]:
                raise BindError("with SELECT DISTINCT, ORDER BY may use only expressions of the SELECT list")

    empty = Scope([])
    return Query(rels, joins, where, group_by, aggs, having, items, order_by, sel.distinct,
                 bind_expr(sel.limit, empty) if sel.limit is not None else None,
                 bind_expr(sel.offset, empty) if sel.offset is not None else None)


def _bare_columns(e) -> list:
    """The columns without a table name in an expression not yet resolved."""
    if isinstance(e, Col):
        return [e] if e.table is None else []
    return [c for part in children(e) for c in _bare_columns(part)]


def _flatten(source) -> list:
    """The left-deep tree of Joins of FROM -> [((kind, ON), TableRef), ...]; the first kind is None."""
    if source is None:
        return []
    if isinstance(source, TableRef):
        return [((None, None), source)]
    if not isinstance(source.right, TableRef):
        raise NotSupported("joins in parentheses in FROM are not supported")
    return _flatten(source.left) + [((source.kind, source.on), source.right)]
