"""Operators: each node of a query plan is an iterator that hands over one row at a time (the Volcano model).

Chapter 8 explains the iterator model: an operator asks the one below it for a row, and only then does that
one fetch the rows it needs; so once Limit has enough rows, nothing below it reads any more. Each operator is a
subclass of Op:

    columns     what each output column is: (item of FROM, column), or an expression after aggregation
    __iter__    hands over the output rows (tuples) in order; each traversal starts again from the beginning
    describe()  one line for EXPLAIN
    children()  the operators below

rows_out counts the rows the operator has handed over in all, and loops the times it was traversed from the
beginning (for EXPLAIN ANALYZE). Inputs: the planner builds the operators; they read the tables through the
buffer pool (Chapter 6) and the indexes (Chapter 7), and evaluate the functions that expr.compile_expr made.
"""

import heapq

from ..sort import ExternalSort
from .expr import Aggregate, Desc, sort_key, truth


class Op:
    rows_out = loops = 0

    def children(self) -> list:
        return []

    def __iter__(self):
        self.loops += 1
        for row in self.rows():
            self.rows_out += 1
            yield row

    def rows(self):
        raise NotImplementedError

    def explain(self, analyze: bool = False, depth: int = 0) -> list[str]:
        line = "  " * depth + self.describe()
        if analyze:
            line += f"  (rows={self.rows_out}" + (f", loops={self.loops})" if self.loops > 1 else ")")
        lines = [line]
        for child in self.children():
            lines += child.explain(analyze, depth + 1)
        return lines


# ---------------------------------------------------------------- scans
class SeqScan(Op):
    """A sequential scan: the pages of the heap file in order, each released once its rows are taken."""

    def __init__(self, rel_no: int, rel):
        self.rel_no, self.rel = rel_no, rel
        self.columns = [(rel_no, j) for j in range(len(rel.table.schema))]

    def with_rids(self):
        yield from self.rel.table.heap.scan()

    def rows(self):
        for _, row in self.with_rids():
            yield row

    def describe(self):
        t = self.rel.table.name
        return f"SeqScan {t}" + (f" AS {self.rel.alias}" if self.rel.alias != t else "")


class IndexScan(Op):
    """An index scan: the entries of the B+ tree whose keys lie in the range, each row then fetched from the heap
    by its RID.

    With only=True it is an index-only scan: the columns the query uses are all in the key, so the heap is not
    read (the other columns are None)."""

    def __init__(self, rel_no: int, rel, index, lo=None, hi=None, lo_inc=True, hi_inc=True,
                 text: str = "", only: bool = False):
        self.rel_no, self.rel, self.index = rel_no, rel, index
        self.lo, self.hi, self.lo_inc, self.hi_inc = lo, hi, lo_inc, hi_inc
        self.text, self.only = text, only
        self.columns = [(rel_no, j) for j in range(len(rel.table.schema))]
        self.heap_fetches = 0

    def with_rids(self):
        heap, width = self.rel.table.heap, len(self.rel.table.schema)
        for key, rid in self.index.tree.range(self.lo, self.hi, self.lo_inc, self.hi_inc):
            if self.only:
                row = [None] * width
                for p, v in zip(self.index.positions, key):
                    row[p] = v
                yield rid, tuple(row)
            else:
                self.heap_fetches += 1
                yield rid, heap.get(rid)

    def rows(self):
        for _, row in self.with_rids():
            yield row

    def describe(self):
        t = self.rel.table.name
        kind = "IndexOnlyScan" if self.only else "IndexScan"
        alias = f" AS {self.rel.alias}" if self.rel.alias != t else ""
        return f"{kind} {t}{alias} USING {self.index.name}" + (f" ({self.text})" if self.text else "")


class OneRow(Op):
    """The input of a SELECT without FROM: one row with no columns."""
    columns = []

    def rows(self):
        yield ()

    def describe(self):
        return "OneRow"


# ---------------------------------------------------------------- row by row
class Filter(Op):
    def __init__(self, child: Op, pred, text: str):
        self.child, self.pred, self.text, self.columns = child, pred, text, child.columns

    def rows(self):
        return (row for row in self.child if truth(self.pred(row)) == 1)

    def children(self):
        return [self.child]

    def describe(self):
        return f"Filter {self.text}"


class Project(Op):
    def __init__(self, child: Op, fns: list, names: list):
        self.child, self.fns, self.names = child, fns, names
        self.columns = list(names)

    def rows(self):
        return (tuple(f(row) for f in self.fns) for row in self.child)

    def children(self):
        return [self.child]

    def describe(self):
        return "Project " + ", ".join(self.names)


class Limit(Op):
    def __init__(self, child: Op, n, offset: int = 0):
        self.child, self.n, self.offset, self.columns = child, n, offset, child.columns

    def rows(self):
        if self.n is not None and self.n <= 0:
            return
        for i, row in enumerate(self.child):
            if i < self.offset:
                continue
            yield row
            if self.n is not None and i + 1 - self.offset >= self.n:
                return                   # enough rows: ask the input for no more

    def children(self):
        return [self.child]

    def describe(self):
        return f"Limit {self.n}" + (f" OFFSET {self.offset}" if self.offset else "")


class Distinct(Op):
    def __init__(self, child: Op):
        self.child, self.columns = child, child.columns

    def rows(self):
        seen = set()
        for row in self.child:
            if row not in seen:
                seen.add(row)
                yield row

    def children(self):
        return [self.child]

    def describe(self):
        return "Distinct"


# ---------------------------------------------------------------- join
class NestedLoopJoin(Op):
    """For each row of the outer (left) input, the inner (right) input is read again from the beginning.
    kind is 'INNER' or 'LEFT'."""

    def __init__(self, left: Op, right: Op, pred, text: str, kind: str = "INNER"):
        self.left, self.right, self.pred, self.text, self.kind = left, right, pred, text, kind
        self.columns = left.columns + right.columns

    def rows(self):
        pad = (None,) * len(self.right.columns)
        for l in self.left:
            matched = False
            for r in self.right:
                if self.pred is None or truth(self.pred(l + r)) == 1:
                    matched = True
                    yield l + r
            if not matched and self.kind == "LEFT":
                yield l + pad

    def children(self):
        return [self.left, self.right]

    def describe(self):
        kind = "LeftNestedLoopJoin" if self.kind == "LEFT" else "NestedLoopJoin"
        return kind + (f" ON {self.text}" if self.text else "")


class IndexNestedLoopJoin(Op):
    """For each row of the outer input, its key is looked up in an index of the inner table, so the inner table
    is not read whole."""

    def __init__(self, left: Op, rel_no: int, rel, index, key_fns: list, residual, text: str, kind: str = "INNER"):
        self.left, self.rel_no, self.rel, self.index = left, rel_no, rel, index
        self.key_fns, self.residual, self.text, self.kind = key_fns, residual, text, kind
        self.columns = left.columns + [(rel_no, j) for j in range(len(rel.table.schema))]

    def rows(self):
        heap, pad = self.rel.table.heap, (None,) * len(self.rel.table.schema)
        for l in self.left:
            key = tuple(f(l) for f in self.key_fns)
            matched = False
            if None not in key:                      # a NULL key never matches
                for rid in self.index.tree.search(key):
                    row = l + heap.get(rid)
                    if self.residual is None or truth(self.residual(row)) == 1:
                        matched = True
                        yield row
            if not matched and self.kind == "LEFT":
                yield l + pad

    def children(self):
        return [self.left]

    def describe(self):
        kind = "LeftIndexNestedLoopJoin" if self.kind == "LEFT" else "IndexNestedLoopJoin"
        return f"{kind} {self.rel.table.name} USING {self.index.name} ON {self.text}"


class HashJoin(Op):
    """An equijoin: the right input is read once into a hash table (build), then
    the left input is read once, each row looking up its key (probe)."""

    def __init__(self, left: Op, right: Op, left_keys: list, right_keys: list,
                 residual, text: str, kind: str = "INNER"):
        self.left, self.right = left, right
        self.left_keys, self.right_keys = left_keys, right_keys
        self.residual, self.text, self.kind = residual, text, kind
        self.columns = left.columns + right.columns

    def rows(self):
        table = {}
        for r in self.right:                 # build: read the right input once
            key = tuple(f(r) for f in self.right_keys)
            if None not in key:              # a NULL key never matches: left out
                table.setdefault(key, []).append(r)
        pad = (None,) * len(self.right.columns)
        for l in self.left:                  # probe: read the left input once
            key = tuple(f(l) for f in self.left_keys)
            matched = False
            for r in table.get(key, []) if None not in key else []:
                if self.residual is None or truth(self.residual(l + r)) == 1:
                    matched = True
                    yield l + r
            if not matched and self.kind == "LEFT":
                yield l + pad

    def children(self):
        return [self.left, self.right]

    def describe(self):
        return ("LeftHashJoin" if self.kind == "LEFT" else "HashJoin") + f" ON {self.text}"


# ---------------------------------------------------------------- aggregation and sorting
class HashAggregate(Op):
    """Grouping by a hash table: each group keeps one state per aggregate. Output: the grouping key, then the
    aggregates' results. NULL keys form one group."""

    def __init__(self, child: Op, key_fns: list, aggs: list, arg_fns: list, columns: list, text: str):
        self.child, self.key_fns, self.aggs, self.arg_fns = child, key_fns, aggs, arg_fns
        self.columns, self.text = columns, text

    def _state(self):
        return [Aggregate(a.name, arg is None, a.distinct) for a, arg in zip(self.aggs, self.arg_fns)]

    def rows(self):
        groups = {}
        for row in self.child:
            key = tuple(f(row) for f in self.key_fns)
            state = groups.get(key)
            if state is None:
                state = groups[key] = self._state()
            for acc, f in zip(state, self.arg_fns):
                acc.add(None if f is None else f(row))
        if not groups and not self.key_fns:          # no GROUP BY: an empty input still gives one row
            groups[()] = self._state()
        for key, state in groups.items():
            yield key + tuple(acc.result() for acc in state)

    def children(self):
        return [self.child]

    def describe(self):
        return "HashAggregate " + self.text


class Sort(Op):
    """Sorting, which blocks: it reads all of its input before handing over the first row. Input larger than
    memory_pages pages is sorted by external merge sort (Chapter 7)."""

    def __init__(self, child: Op, key_fns: list, descending: list, text: str, memory_pages: int, page_size: int):
        self.child, self.key_fns, self.descending, self.text = child, key_fns, descending, text
        self.memory_pages, self.page_size, self.columns = memory_pages, page_size, child.columns
        self.sorter = None

    def key(self, row):
        return tuple(Desc(sort_key(f(row))) if d else sort_key(f(row))
                     for f, d in zip(self.key_fns, self.descending))

    def rows(self):
        self.sorter = ExternalSort(self.key, self.memory_pages, self.page_size)
        yield from self.sorter.sort(self.child)

    def children(self):
        return [self.child]

    def describe(self):
        return f"Sort {self.text}"


class TopN(Sort):
    """ORDER BY ... LIMIT n: only the n smallest rows so far are kept, in a heap, instead of sorting them all
    (PostgreSQL's top-N heapsort)."""

    def __init__(self, child: Op, key_fns: list, descending: list, text: str, n: int):
        super().__init__(child, key_fns, descending, text, 0, 0)
        self.n = n

    def rows(self):
        yield from heapq.nsmallest(self.n, self.child, key=self.key)   # equal keys keep their order

    def describe(self):
        return f"TopN {self.n} BY {self.text}"
