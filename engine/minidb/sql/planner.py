"""The planner: it turns the binder's Query into a tree of operators, a query plan.

Chapter 8 states the engine's rules. The planner applies rules only and estimates no costs:
  R1 Push conditions down: a condition on one table goes onto the scan of that table; one on several tables
     goes onto the first join that has them all. A WHERE condition on the right table of a LEFT JOIN is not
     pushed below the join (that would change the result); only the conditions of ON may be.
  R2 Access paths: when conditions fix a prefix of an index's key (equalities first, then at most one range),
     an index scan; when the query uses only columns of the key, the heap is not read at all (index-only scan).
  R3 Join methods: an index of the inner table on the join columns gives an index nested loop join; else an
     equality condition gives a hash join; else a nested loop join.
  R4 When an index hands over the rows in the order of ORDER BY, no Sort; with LIMIT n and n + OFFSET at most
     1,000, only the smallest n + OFFSET rows are kept (TopN).
Joins follow the order of FROM, as a left-deep tree. PostgreSQL chooses orders and methods by estimated costs
(Chapter 8).

The B+ trees leave out the rows whose key has a NULL, so an index is used only when no column of its key can
be NULL in the rows wanted: the column is declared NOT NULL, or a condition of the query excludes NULL
(x = 3, x > 3, and the like). An index is used for a comparison with a constant of the same kind only (a
number for an INTEGER or REAL column, a string for a TEXT one), since the engine does not convert by affinity.

Inputs: a Query from binder.py, whose names are resolved and whose grouping is checked, and the catalog. LIMIT
and OFFSET take an INTEGER of 64 bits, a REAL with an integer value, or a string that reads as one (SQLite's
OP_MustBeInt); anything else raises BindError ("datatype mismatch"), and so does INDEXED BY an index that the
query cannot use.
"""

from dataclasses import dataclass

from ..errors import BindError
from .ast import BinOp, ColRef, Star, Unary, children, sql
from .binder import Query, Rel
from .expr import _NUMBER_PREFIX, INT_MAX, INT_MIN, _and, _num, compile_expr
from .operators import (Distinct, Filter, HashAggregate, HashJoin, IndexNestedLoopJoin, IndexScan, Limit,
                        NestedLoopJoin, OneRow, Project, SeqScan, Sort, TopN)

FLIP = {"=": "=", "<": ">", "<=": ">=", ">": "<", ">=": "<="}
NULL_REJECTING = {"=", "<>", "<", "<=", ">", ">=", "LIKE", "BETWEEN", "IN"}


def must_be_int(v, clause: str) -> int:
    """v as the INTEGER that LIMIT or OFFSET needs (SQLite's OP_MustBeInt), or BindError ("datatype mismatch")."""
    if isinstance(v, str):
        m = _NUMBER_PREFIX.match(v)
        v = _num(v) if m and not v[m.end():].strip(" \t\n\v\f\r") else None
    if isinstance(v, float) and v.is_integer() and -(2.0**63) <= v < 2.0**63:
        v = int(v)
    if not isinstance(v, int) or not INT_MIN <= v <= INT_MAX:
        raise BindError(f"datatype mismatch: {clause} takes an integer")
    return v


def rels_of(e) -> set:
    """The items of FROM an expression uses, by number."""
    if isinstance(e, ColRef):
        return {e.rel}
    out = set()
    for c in children(e):
        out |= rels_of(c)
    return out


def colrefs(e, out: set) -> set:
    if isinstance(e, ColRef):
        out.add((e.rel, e.col))
    for c in children(e):
        colrefs(c, out)
    return out


def text_of(conds: list) -> str:
    return " AND ".join(sql(c, 2) for c in conds)


def _slot_key(c):
    """A column has one position, whatever label it was written with."""
    return (c.rel, c.col) if isinstance(c, ColRef) else c


def resolver(columns: list):
    """An operator's output columns -> a function giving an expression's position in the output row (None if
    it is not there).

    Each entry of columns is (item of FROM, column), or after aggregation an expression (a grouping key or an
    aggregate)."""
    where = {}
    for i, c in enumerate(columns):
        where.setdefault(_slot_key(c), i)

    def resolve(e):
        try:
            return where.get(_slot_key(e))
        except TypeError:                            # an expression that cannot be a dict key
            return None
    return resolve


@dataclass
class Plan:
    root: object
    columns: list                                    # the names of the output columns

    def explain(self, analyze: bool = False) -> str:
        return "\n".join(self.root.explain(analyze))


class Planner:
    def __init__(self, catalog, params=(), sort_memory_pages: int = 64, page_size: int = 4096):
        self.catalog, self.params = catalog, params
        self.sort_memory_pages, self.page_size = sort_memory_pages, page_size

    def compile(self, e, columns: list):
        return compile_expr(e, resolver(columns), self.params)

    def const(self, e):
        return compile_expr(e, lambda x: None, self.params)(())

    # ------------------------------------------------------------- SELECT
    def plan(self, q: Query) -> Plan:
        self.rels = q.rels
        refs = set()
        for e in ([e for e, _ in q.items] + q.where + q.group_by + [q.having] + [e for e, _ in q.order_by]
                  + [c for j in q.joins[1:] for c in j[1]]):
            if e is not None:
                colrefs(e, refs)
        n = len(q.rels)
        nullable = [k > 0 and q.joins[k][0] == "LEFT" for k in range(n)]
        local = [[] for _ in range(n)]               # pushed onto the scan of item k
        join_preds = [[] for _ in range(n)]          # the conditions of join k
        after = [[] for _ in range(n)]               # conditions for after join k only
        top = []                                     # conditions on no table

        def place(c, from_on_of=None):
            s = rels_of(c)
            if from_on_of is not None and nullable[from_on_of]:   # the ON of a LEFT JOIN
                (local if s == {from_on_of} else join_preds)[from_on_of].append(c)
                return
            if not s:
                top.append(c)
                return
            k = max(s)
            if nullable[k]:
                after[k].append(c)
            elif len(s) == 1:
                local[k].append(c)
            else:
                join_preds[k].append(c)

        for c in q.where:
            place(c)
        for k in range(1, n):
            for c in q.joins[k][1]:
                place(c, from_on_of=k)

        if n == 0:
            node, order_done = OneRow(), False
        else:
            node, order_done = self.access_path(0, q.rels[0], local[0], refs, q.order_by if n == 1 else None,
                                                q.grouped, q.limit is not None)
            for k in range(1, n):
                node = self.join(node, k, q.rels[k], q.joins[k][0], join_preds[k], local[k], refs)
                if after[k]:
                    node = Filter(node, self.compile_all(after[k], node.columns), text_of(after[k]))
        if top:
            node = Filter(node, self.compile_all(top, node.columns), text_of(top))

        if q.grouped:
            node = self.aggregate(node, q)
        top_n = self.top_n(q)
        if q.order_by and not q.distinct and not order_done:
            node = self.sort(node, [(e, d) for e, d in q.order_by], top_n)
        names = [name for _, name in q.items]
        node = Project(node, [self.compile(e, node.columns) for e, _ in q.items], names)
        if q.distinct:
            node = Distinct(node)
            if q.order_by:
                exprs = [e for e, _ in q.items]
                keys = [(exprs.index(e), d) for e, d in q.order_by]
                node = Sort(node, [(lambda row, i=i: row[i]) for i, _ in keys], [d for _, d in keys],
                            ", ".join(sql(e) + (" DESC" if d else "") for e, d in q.order_by),
                            self.sort_memory_pages, self.page_size)
        if q.limit is not None:                      # the grammar has no OFFSET without LIMIT
            limit, offset = self.limit_offset(q)
            node = Limit(node, None if limit < 0 else limit, max(offset, 0))
        return Plan(node, names)

    def limit_offset(self, q: Query) -> tuple:
        """The values of LIMIT and OFFSET, by SQLite's rule: each must be an INTEGER, or a REAL or a TEXT holding
        a number with an integer value within 64 bits ('2.0' is 2); anything else, NULL too, raises BindError.
        As in SQLite, LIMIT 0 gives no rows and OFFSET is then not looked at."""
        limit = must_be_int(self.const(q.limit), "LIMIT")
        offset = 0 if q.offset is None or limit == 0 else must_be_int(self.const(q.offset), "OFFSET")
        return limit, offset

    def compile_all(self, conds: list, columns: list):
        fns = [self.compile(c, columns) for c in conds]
        if len(fns) == 1:
            return fns[0]

        def all_of(row):
            v = 1
            for f in fns:
                v = _and(v, f(row))
                if v == 0:
                    return 0
            return v
        return all_of

    # ------------------------------------------------------------- R2: access paths
    def access_path(self, k: int, rel: Rel, conds: list, refs: set, order_by=None, grouped=False, limited=False):
        """The scan of item k (R2) with a Filter on it. Returns (operator, ordered by ORDER BY already)."""
        op, rest, ordered = self.scan(k, rel, conds, refs, order_by, grouped, limited)
        if rest:
            op = Filter(op, self.compile_all(rest, op.columns), text_of(rest))
        return op, ordered

    def scan(self, k: int, rel: Rel, conds: list, refs: set, order_by=None, grouped=False, limited=False):
        """Choose a scan: returns (scan operator, conditions still to check, ordered by ORDER BY already).
        limited: the query has LIMIT. An index used for its order alone (R4) pays only with LIMIT."""
        candidates = [] if rel.not_indexed else self.indexes_of(rel)
        not_null = self.not_null_columns(k, rel, conds)
        best = None
        for ix in candidates:
            if not all(p in not_null for p in ix.positions):
                continue                             # the index lacks the rows with a NULL key
            m = self.match_index(k, rel, ix, conds)
            score = (len(m["eq"]), m["lower"] is not None or m["upper"] is not None, ix.unique)
            if ((m["eq"] or m["lower"] or m["upper"] or rel.indexed_by is not None)
                    and (best is None or score > best[0])):
                best = (score, ix, m)
        wanted = [(e.col, d) for e, d in order_by or [] if isinstance(e, ColRef) and e.rel == k]
        if best is None and limited and order_by and not grouped and len(wanted) == len(order_by):
            for ix in candidates:                    # R4: no condition fits, but the index has the order wanted
                if all(p in not_null for p in ix.positions) and self.gives_order(ix, 0, wanted):
                    best = ((0, False, ix.unique), ix, {"eq": [], "lower": None, "upper": None, "used": []})
                    break
        if best is None:
            if rel.indexed_by is not None:
                raise BindError(f"INDEXED BY {rel.indexed_by}: this query cannot use the index")
            return SeqScan(k, rel), conds, False
        _, ix, m = best
        eq = [self.const(v) for v in m["eq"]]
        lo = hi = None
        lo_inc = hi_inc = True
        if m["eq"] or m["lower"]:
            lo = tuple(eq) + ((self.const(m["lower"][0]),) if m["lower"] else ())
            lo_inc = m["lower"][1] if m["lower"] else True
        if m["eq"] or m["upper"]:
            hi = tuple(eq) + ((self.const(m["upper"][0]),) if m["upper"] else ())
            hi_inc = m["upper"][1] if m["upper"] else True
        rest = [c for c in conds if not any(c is u for u in m["used"])]
        if None in (lo or ()) or None in (hi or ()):   # compared with NULL: no row matches
            lo, hi, lo_inc, hi_inc, rest = (), (), False, False, []
        mine = {c for r, c in refs if r == k}
        only = mine <= set(ix.positions)
        op = IndexScan(k, rel, ix, lo, hi, lo_inc, hi_inc, text_of(m["used"]), only)
        ordered = (bool(order_by) and not grouped and len(wanted) == len(order_by)
                   and self.gives_order(ix, len(m["eq"]), wanted))
        return op, rest, ordered

    def indexes_of(self, rel: Rel) -> list:
        from_catalog = self.catalog.indexes_on(rel.table.name)
        if rel.indexed_by is not None:
            return [ix for ix in from_catalog if ix.name.lower() == rel.indexed_by.lower()]
        return list(from_catalog)

    @staticmethod
    def gives_order(ix, n_eq: int, wanted: list) -> bool:
        """With its first n_eq columns fixed, is the index in the order ORDER BY wants (ascending only)?"""
        rest = ix.positions[n_eq:]
        return (all(not d for _, d in wanted) and len(wanted) <= len(rest)
                and [c for c, _ in wanted] == rest[:len(wanted)])

    def not_null_columns(self, k: int, rel: Rel, conds: list) -> set:
        """The columns that cannot be NULL: declared NOT NULL, or in a comparison of conds that excludes NULL
        (for IN, only its left side)."""
        out = {j for j, c in enumerate(rel.table.schema.columns) if c.not_null}
        for c in conds:
            if isinstance(c, BinOp) and c.op in NULL_REJECTING:
                # a column in the list of IN does not have to be non-NULL: 5 IN (NULL, 5) is TRUE
                right = [] if c.op == "IN" else list(c.right) if isinstance(c.right, tuple) else [c.right]
                for side in [c.left] + right:
                    if isinstance(side, ColRef) and side.rel == k:
                        out.add(side.col)
            if isinstance(c, Unary) and c.op == "IS NOT NULL" and isinstance(c.operand, ColRef):
                out.add(c.operand.col)
        return out

    def match_index(self, k: int, rel: Rel, ix, conds: list) -> dict:
        """The conditions that fix a prefix of the index's key: equalities on the first columns, then a lower
        and an upper bound on the next one."""
        def column_vs_const(c):
            """Is c "column of item k, comparison, constant"? If so, returns (column, operator, constant)."""
            if not isinstance(c, BinOp):
                return None
            if c.op == "BETWEEN" and isinstance(c.left, ColRef) and c.left.rel == k \
                    and not rels_of(c.right[0]) and not rels_of(c.right[1]):
                return c.left.col, "BETWEEN", c.right
            if c.op not in FLIP:
                return None
            if isinstance(c.left, ColRef) and c.left.rel == k and not rels_of(c.right):
                return c.left.col, c.op, c.right
            if isinstance(c.right, ColRef) and c.right.rel == k and not rels_of(c.left):
                return c.right.col, FLIP[c.op], c.left
            return None

        typed = {j: col.type for j, col in enumerate(rel.table.schema.columns)}
        facts = []
        for c in conds:
            f = column_vs_const(c)
            if f and self.comparable(typed.get(f[0]), f[2]):
                facts.append((c, *f))
        out = {"eq": [], "lower": None, "upper": None, "used": []}
        for p in ix.positions:
            eq = next(((c, v) for c, col, op, v in facts if col == p and op == "="), None)
            if eq is not None:
                out["eq"].append(eq[1])
                out["used"].append(eq[0])
                continue
            for c, col, op, v in facts:              # the next column: a range
                if col != p:
                    continue
                if op == "BETWEEN" and out["lower"] is None and out["upper"] is None:
                    out["lower"], out["upper"] = (v[0], True), (v[1], True)
                elif op in (">", ">=") and out["lower"] is None:
                    out["lower"] = (v, op == ">=")
                elif op in ("<", "<=") and out["upper"] is None:
                    out["upper"] = (v, op == "<=")
                else:
                    continue
                out["used"].append(c)
            break
        return out

    def same_kind(self, e, col_type) -> bool:
        """Is the outer expression e of the kind of the inner column (a number for INTEGER and REAL, a string for
        TEXT)? Only a column of the outer input qualifies."""
        if not isinstance(e, ColRef):
            return False
        t = self.rels[e.rel].table.schema.columns[e.col].type
        return (t == "TEXT") == (col_type == "TEXT")

    def comparable(self, col_type, e) -> bool:
        """An index is used only for a constant of the column's kind (a number for an INTEGER or REAL column, a
        string for a TEXT one)."""
        if isinstance(e, tuple):
            return all(self.comparable(col_type, x) for x in e)
        v = self.const(e)
        if v is None:
            return True                              # compared with NULL: the result is empty, as scan knows
        return isinstance(v, str) if col_type == "TEXT" else isinstance(v, (int, float))

    # ------------------------------------------------------------- R3: joins
    def join(self, left, k: int, rel: Rel, kind: str, preds: list, local: list, refs: set):
        kind = "LEFT" if kind == "LEFT" else "INNER"
        equi = []                                    # (left expression, right expression, condition)
        for c in preds:
            if isinstance(c, BinOp) and c.op == "=":
                a, b = rels_of(c.left), rels_of(c.right)
                if b == {k} and a and k not in a:
                    equi.append((c.left, c.right, c))
                elif a == {k} and b and k not in b:
                    equi.append((c.right, c.left, c))
        # 1. index nested loop join: equalities fix a prefix of the key of an index of the inner table
        if not rel.not_indexed:
            not_null = self.not_null_columns(k, rel, local + [c for _, _, c in equi])
            best = None
            for ix in self.indexes_of(rel):
                if not all(p in not_null for p in ix.positions):
                    continue
                bound = []
                for p in ix.positions:
                    hit = next(((l, c) for l, r, c in equi if isinstance(r, ColRef) and r.col == p
                                and self.same_kind(l, rel.table.schema.columns[p].type)), None)
                    if hit is None:
                        break
                    bound.append(hit)
                if bound and (best is None or len(bound) > len(best[1])):
                    best = (ix, bound)
            if best is not None:
                ix, bound = best
                used = [c for _, c in bound]
                residual = [c for c in preds if not any(c is u for u in used)] + local
                columns = left.columns + [(k, j) for j in range(len(rel.table.schema))]
                key_fns = [self.compile(l, left.columns) for l, _ in bound]
                return IndexNestedLoopJoin(left, k, rel, ix, key_fns,
                                           self.compile_all(residual, columns) if residual else None,
                                           text_of(used + residual), kind)
        right, _ = self.access_path(k, rel, local, refs)
        columns = left.columns + right.columns
        # 2. hash join: an equality condition
        if equi:
            residual = [c for c in preds if not any(c is u for _, _, u in equi)]
            return HashJoin(left, right, [self.compile(l, left.columns) for l, _, _ in equi],
                            [self.compile(r, right.columns) for _, r, _ in equi],
                            self.compile_all(residual, columns) if residual else None, text_of(preds), kind)
        # 3. nested loop join
        return NestedLoopJoin(left, right, self.compile_all(preds, columns) if preds else None,
                              text_of(preds), kind)

    # ------------------------------------------------------------- aggregation and sorting
    def aggregate(self, node, q: Query):
        key_fns = [self.compile(g, node.columns) for g in q.group_by]
        arg_fns = [None if isinstance(a.args[0], Star) else self.compile(a.args[0], node.columns)
                   for a in q.aggregates]
        text = (f"BY {', '.join(sql(g) for g in q.group_by)}" if q.group_by else "(one group)") + \
            (": " + ", ".join(sql(a) for a in q.aggregates) if q.aggregates else "")
        node = HashAggregate(node, key_fns, q.aggregates, arg_fns, list(q.group_by) + list(q.aggregates), text)
        if q.having is not None:
            node = Filter(node, self.compile(q.having, node.columns), sql(q.having))
        return node

    def top_n(self, q: Query):
        """n when only the first n = LIMIT + OFFSET rows after ORDER BY are wanted and n is at most 1,000;
        otherwise None, and the rows are sorted as usual."""
        if q.limit is None:
            return None
        limit, offset = self.limit_offset(q)
        if 0 <= limit and limit + max(offset, 0) <= 1000:
            return limit + max(offset, 0)
        return None

    def sort(self, node, order: list, top_n=None):
        keys, desc = [self.compile(e, node.columns) for e, _ in order], [d for _, d in order]
        text = ", ".join(sql(e) + (" DESC" if d else "") for e, d in order)
        if top_n is not None:
            return TopN(node, keys, desc, text, top_n)
        return Sort(node, keys, desc, text, self.sort_memory_pages, self.page_size)
