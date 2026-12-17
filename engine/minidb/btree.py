"""B+ trees: each node is a page, a slotted page whose slots are kept in key order.

The B+ tree of Chapter 7, with its searches FindLeaf (find_leaf) and RangeScan (range). The chapter's leaf
capacity L and fanout limit F are counted here in bytes; with entries of equal length they are counts.

  * A leaf (LEAF): each slot is an entry (key, RID), in the order of (key, RID); the header's next is the leaf
    to the right. Keys may repeat: the entries of one key differ in their RIDs, so all entries are distinct.
  * An inner node (INNER): the header's next is the leftmost child c0; slot i-1 is (separator s_i, child c_i) for i >= 1.
    c0 holds the entries below s_1, and c_i those at least s_i and below s_{i+1}.

A search goes down from the root and reads one page a level (visits counts the nodes read); a range query
then follows the leaf chain to the right. An insertion into a full leaf splits it and copies a separator up;
a full inner node splits too and moves its middle separator up. A deletion only removes the entry from its
leaf and merges no nodes, so the tree is a relaxed B+ tree (Chapter 7).

A separator carries a RID only when it must: when the keys on its two sides differ, it is (key, LOW_RID)
(PostgreSQL calls this suffix truncation). The root's page number never changes, so a catalog records it
once: when the root splits, its content moves to a new page and the root becomes an inner node above the two
halves. A row with a NULL in its key is not indexed (PostgreSQL's and SQLite's B-trees do index NULLs).

Inputs: a key is a tuple that the key schema's check accepts: insert and build pass it through check, which
raises ValueError or TypeError for a key of another length, type or range; delete and the searches do not check
keys but compare them as Python tuples: a value that Python cannot compare with a stored one (a string for an
INTEGER column) raises TypeError when a comparison is made, a float or a bool equal to a stored integer matches
it (delete((3.0,), rid) removes the entry of 3), and a tuple of another length is taken as a prefix by the
searches and matches nothing in delete. A key that contains None is skipped by insert, delete and build. An
entry, as an inner-node record with its slot, takes at most max_entry = (page size - HEADER) // 4 bytes, so
that both halves of a split fit; a longer one makes insert raise ValueError before any page changes, and build
raise it when it reaches that entry, after it has allocated pages for the entries before it (those pages stay
in the file, unused). A RID is a pair of integers (page, slot) with
0 <= page < NONE and 0 <= slot <= 0xFFFF, else ValueError (LOW_RID is written as (NONE, 0xFFFF), which no RID
uses). Inserting an entry that is already there changes nothing, and delete returns False for an entry that
is not there. build takes the entries in strictly increasing (key, RID) order and 0.5 <= fill <= 1, else
ValueError. lo and hi of range are prefixes of keys (tuples of the first columns' values) or None. One thread
at a time (Chapter 9 adds the locks).
"""

import struct
from bisect import bisect_left, bisect_right

from .buffer import BufferPool
from .page import HEADER, INNER, LEAF, NONE, SLOT, SlottedPage
from .record import Schema

_RID = struct.Struct(">IH")       # (page number, slot number)
_CHILD = struct.Struct(">I")
LOW_RID = (-1, -1)                # below every RID: (key, LOW_RID) comes before all the entries of that key
_LOW_RID_CODE = (NONE, 0xFFFF)    # how LOW_RID is written in a page (no real RID has the page number NONE)


def _check_rid(rid: tuple) -> None:
    """A RID is (page, slot) with 0 <= page < NONE and 0 <= slot <= 0xFFFF."""
    if (len(rid) != 2 or not all(isinstance(x, int) and not isinstance(x, bool) for x in rid)
            or not (0 <= rid[0] < NONE and 0 <= rid[1] <= 0xFFFF)):
        raise ValueError(f"not a RID: {rid!r}; a RID is (page, slot) with 0 <= page < {NONE} and 0 <= slot <= 65535")


class _Sorted:
    """A node seen as a sorted sequence: when bisect searches it, only the slots it compares are decoded."""

    def __init__(self, node: SlottedPage, decode):
        self.node, self.decode = node, decode

    def __len__(self) -> int:
        return self.node.n_slots

    def __getitem__(self, i: int):
        return self.decode(self.node.get(i))


def _used(page: SlottedPage) -> int:
    return len(page.data) - page.free_space()


def _split_point(recs: list[bytes], lo: int, hi: int) -> int:
    """The split point m: the first m records reach half of all the bytes. Keys
    differ in length, so a node is split by bytes, not by count; m is kept between
    lo and hi."""
    total, acc = sum(len(r) + SLOT for r in recs), 0
    for m, r in enumerate(recs, start=1):
        acc += len(r) + SLOT
        if 2 * acc >= total:
            return min(max(m, lo), hi)
    return hi


def _before_lo(key: tuple, lo, inclusive: bool) -> bool:
    """Is key before the lower bound? lo is a prefix of keys: only the first len(lo) columns of key count."""
    if lo is None:
        return False
    head = key[:len(lo)]
    return head < lo or (head == lo and not inclusive)


def _after_hi(key: tuple, hi, inclusive: bool) -> bool:
    """Is key after the upper bound? hi is a prefix of keys."""
    if hi is None:
        return False
    head = key[:len(hi)]
    return head > hi or (head == hi and not inclusive)


class BPlusTree:
    """A B+ tree: one node a page; leaves hold (key, RID), inner nodes separators and children; the leaves form
    the leaf chain."""

    def __init__(self, pool: BufferPool, root: int, key_schema: Schema):
        self.pool, self.root, self.key = pool, root, key_schema
        self.visits = 0                              # the nodes (pages) read
        self._last_visit = None
        # an entry takes at most a quarter of the usable space, so that both halves of a split fit (Chapter 7)
        self.max_entry = (pool.pager.page_size - HEADER) // 4

    @staticmethod
    def create(pool: BufferPool) -> int:
        """Allocate an empty tree (one empty leaf as the root) and return the root's page number."""
        f = pool.new_page(LEAF)
        pool.unpin(f.page_no)
        return f.page_no

    # ------------------------------------------------------------- encoding
    def _leaf_rec(self, key: tuple, rid) -> bytes:
        """(key, RID) -> a slot of a leaf: the RID in 6 bytes, then the key's record."""
        return _RID.pack(*rid) + self.key.encode(key)

    def _leaf_entry(self, rec: bytes) -> tuple:
        """A slot of a leaf -> (key, RID)."""
        return self.key.decode(rec[_RID.size:]), _RID.unpack_from(rec, 0)

    def _inner_rec(self, sep: tuple, child: int) -> bytes:
        """(separator, child) -> a slot of an inner node: the child in 4 bytes, the RID in 6, then the key's
        record."""
        key, rid = sep
        rid = _LOW_RID_CODE if rid == LOW_RID else rid
        return _CHILD.pack(child) + _RID.pack(*rid) + self.key.encode(key)

    def _inner_entry(self, rec: bytes) -> tuple:
        """A slot of an inner node -> (separator, child); a separator is a (key, RID)."""
        child = _CHILD.unpack_from(rec, 0)[0]
        rid = _RID.unpack_from(rec, _CHILD.size)
        rid = LOW_RID if rid == _LOW_RID_CODE else rid
        return (self.key.decode(rec[_CHILD.size + _RID.size:]), rid), child

    def _separator(self, left_last: bytes, right_first: bytes) -> tuple:
        """The separator that a leaf split copies up: the first entry of the right half. When the keys on the
        two sides differ, only the key is kept and the RID becomes LOW_RID, so that a search for that key
        goes straight to the right half without reading the left leaf first."""
        (left_key, _), (key, rid) = self._leaf_entry(left_last), self._leaf_entry(right_first)
        return (key, LOW_RID) if left_key < key else (key, rid)

    def _separator_of(self, rec: bytes) -> tuple:
        """A slot of an inner node -> its separator."""
        return self._inner_entry(rec)[0]

    def _entries(self, node: SlottedPage) -> list:
        """All of a node's entries, decoded in slot order: (key, RID) in a leaf, (separator, child) in an
        inner node."""
        decode = self._leaf_entry if node.kind == LEAF else self._inner_entry
        return [decode(node.get(i)) for i in range(node.n_slots)]

    def _records_from(self, leaf: SlottedPage, target) -> list[bytes]:
        """The records of a leaf from its first entry not below target on, not decoded; all of them when target
        is None."""
        start = 0 if target is None else bisect_left(_Sorted(leaf, self._leaf_entry), target)
        return [leaf.get(i) for i in range(start, leaf.n_slots)]

    def _visit(self, page_no: int):
        """Reading a node is reading a page. A read of the page just read (as when a search goes on to read the
        entries of the leaf it found) is not counted again."""
        if page_no != self._last_visit:
            self.visits += 1
            self._last_visit = page_no
        return self.pool.page(page_no)

    # ------------------------------------------------------------- search
    def _child_for(self, node: SlottedPage, target: tuple) -> int:
        """The child of an inner node that holds target: with i separators at most target,
        the child c_i."""
        i = bisect_right(_Sorted(node, self._separator_of), target)
        return node.next if i == 0 else _CHILD.unpack_from(node.get(i - 1), 0)[0]

    def find_leaf(self, target: tuple) -> int:
        """FindLeaf: go down from the root to the leaf that holds (or would hold) the
        entry target, and return that leaf's page number."""
        no, self._last_visit = self.root, None
        while True:
            with self._visit(no) as node:
                if node.kind == LEAF:
                    return no
                no = self._child_for(node, target)

    def _leftmost_leaf(self) -> int:
        """The leftmost leaf: the first child c_0 at every level, that is, FindLeaf(T, -inf)."""
        no, self._last_visit = self.root, None
        while True:
            with self._visit(no) as node:
                if node.kind == LEAF:
                    return no
                no = node.next

    def range(self, lo=None, hi=None, lo_inclusive=True, hi_inclusive=True):
        """RangeScan: generate, in order, the (key, RID) whose keys lie between lo and hi.

        lo and hi are prefixes of keys (tuples); None leaves that side unbounded. For
        instance, with the key (room_id, start_at), range((3,), (3,)) gives every entry
        with room_id = 3, and range((3, t), (3,)) those that also have start_at >= t."""
        first = (lo, LOW_RID) if lo is not None else None
        no = self.find_leaf(first) if first is not None else self._leftmost_leaf()
        while no != NONE:
            with self._visit(no) as leaf:
                recs, no = self._records_from(leaf, first), leaf.next
            first = None                 # later leaves are read from their start
            for rec in recs:
                key, rid = self._leaf_entry(rec)
                if _after_hi(key, hi, hi_inclusive):
                    return               # later keys are at least as large and also past hi
                if not _before_lo(key, lo, lo_inclusive):
                    yield key, rid

    def search(self, key: tuple) -> list:
        """The RIDs of all the entries whose key starts with key (equals it, for a whole key)."""
        return [rid for _, rid in self.range(tuple(key), tuple(key))]

    # ------------------------------------------------------------- insertion
    def insert(self, key: tuple, rid) -> None:
        """Insert: put (key, rid) into the leaf that FindLeaf reaches; a node that does
        not hold it splits, splits travel up, and a split of the root makes the tree one
        level taller."""
        key, rid = tuple(key), tuple(rid)
        _check_rid(rid)
        if None in key:
            return                                   # NULL is not indexed
        key = self.key.check(key)
        if len(self._inner_rec((key, rid), 0)) + SLOT > self.max_entry:
            raise ValueError(f"key too long: an entry takes at most {self.max_entry} bytes")
        self._last_visit = None
        split = self._insert(self.root, (key, rid))
        if split is None:
            return
        # The root split, and the tree grows a level. The root keeps its page number: its
        # present content (the left half of the split) moves to a new page, and the root
        # becomes an inner node with two children.
        sep, right = split
        f = self.pool.new_page(LEAF)    # any kind: the next line copies the whole page
        with self.pool.page(self.root, dirty=True) as root:
            f.data[:] = root.data
            root.data[:] = SlottedPage.new(INNER, len(root.data)).data
            root.next = f.page_no
            root.insert_at(0, self._inner_rec(sep, right))
        self.pool.unpin(f.page_no, dirty=True)

    def _insert(self, no: int, entry: tuple):
        """Put entry into the subtree rooted at page no; when this page splits, return
        (separator, the page number of the new right half)."""
        with self._visit(no) as node:
            child = None if node.kind == LEAF else self._child_for(node, entry)
        if child is None:
            with self.pool.page(no, dirty=True) as leaf:
                i = bisect_left(_Sorted(leaf, self._leaf_entry), entry)
                if i < leaf.n_slots and self._leaf_entry(leaf.get(i)) == entry:
                    return None                      # already there
                rec = self._leaf_rec(*entry)
                if leaf.fits(rec):
                    leaf.insert_at(i, rec)
                    return None
                return self._split_leaf(leaf, i, rec)
        split = self._insert(child, entry)
        if split is None:
            return None
        sep, right = split
        with self.pool.page(no, dirty=True) as node:
            i = bisect_right(_Sorted(node, self._separator_of), sep)
            rec = self._inner_rec(sep, right)
            if node.fits(rec):
                node.insert_at(i, rec)
                return None
            return self._split_inner(node, i, rec)

    def _split_leaf(self, leaf: SlottedPage, i: int, rec: bytes):
        """A leaf split (Insert): put rec at position i, keep the first m records in this
        leaf and move the others to a new leaf; return (separator, the new leaf's page
        number), for the level above to insert."""
        recs = [leaf.get(k) for k in range(leaf.n_slots)]
        recs.insert(i, rec)
        m = _split_point(recs, 1, len(recs) - 1)
        f = self.pool.new_page(LEAF)
        right = SlottedPage(f.data)
        right.next, leaf.next = leaf.next, f.page_no  # chain: leaf -> right -> old next
        leaf.clear()
        for k, r in enumerate(recs[:m]):
            leaf.insert_at(k, r)
        for k, r in enumerate(recs[m:]):
            right.insert_at(k, r)
        self.pool.unpin(f.page_no, dirty=True)
        return self._separator(recs[m - 1], recs[m]), f.page_no

    def _split_inner(self, node: SlottedPage, i: int, rec: bytes):
        """An inner split (Insert): the middle separator moves up to the level above, and
        its child becomes the leftmost child of the right half."""
        recs = [node.get(k) for k in range(node.n_slots)]
        recs.insert(i, rec)
        m = _split_point(recs, 1, len(recs) - 2)
        up, up_child = self._inner_entry(recs[m])
        f = self.pool.new_page(INNER)
        right = SlottedPage(f.data)
        right.next = up_child
        node.clear()
        for k, r in enumerate(recs[:m]):
            node.insert_at(k, r)
        for k, r in enumerate(recs[m + 1:]):
            right.insert_at(k, r)
        self.pool.unpin(f.page_no, dirty=True)
        return up, f.page_no

    # ------------------------------------------------------------- deletion
    def delete(self, key: tuple, rid) -> bool:
        """Remove (key, rid) from its leaf, merging no nodes; True if it was there."""
        entry = (tuple(key), tuple(rid))
        _check_rid(entry[1])
        if None in entry[0]:
            return False
        with self.pool.page(self.find_leaf(entry), dirty=True) as leaf:
            i = bisect_left(_Sorted(leaf, self._leaf_entry), entry)
            if i < leaf.n_slots and self._leaf_entry(leaf.get(i)) == entry:
                leaf.remove_at(i)
                return True
        return False

    # ------------------------------------------------------- building bottom-up
    @classmethod
    def build(cls, pool: BufferPool, key_schema: Schema, entries, fill: float = 0.9) -> int:
        """BulkLoad (bulk loading): build a tree bottom-up from entries sorted by
        (key, RID), and return the root's page number.

        Each page is filled up to the fraction fill of the page, and then a new page is
        started to its right; once the leaves are built, the inner nodes are built level
        by level, until a level has one node: the root."""
        if not 0.5 <= fill <= 1:
            raise ValueError("fill must be between 0.5 and 1")
        tree = cls(pool, NONE, key_schema)
        limit = int(pool.pager.page_size * fill)
        level, f, leaf, prev = [], None, None, None  # level: [(boundary, page_no)]
        for key, rid in entries:
            entry = (tuple(key), tuple(rid))
            try:
                _check_rid(entry[1])
            except ValueError:
                if f is not None:
                    pool.unpin(f.page_no, dirty=True)
                raise
            if None in entry[0]:
                continue
            try:
                entry = (key_schema.check(entry[0]), entry[1])
            except (ValueError, TypeError):
                if f is not None:
                    pool.unpin(f.page_no, dirty=True)
                raise
            if prev is not None and entry <= prev:
                if f is not None:
                    pool.unpin(f.page_no, dirty=True)
                raise ValueError("bulk loading needs the entries "
                                 "in increasing (key, RID) order")
            # as in insert: the entry fits in either half of a split
            if len(tree._inner_rec(entry, 0)) + SLOT > tree.max_entry:
                if f is not None:
                    pool.unpin(f.page_no, dirty=True)
                raise ValueError(f"key too long: an entry takes at most "
                                 f"{tree.max_entry} bytes")
            rec = tree._leaf_rec(*entry)
            if leaf is None or _used(leaf) + len(rec) + SLOT > limit:
                new = pool.new_page(LEAF)
                if leaf is not None:
                    leaf.next = new.page_no
                    pool.unpin(f.page_no, dirty=True)
                f, leaf = new, SlottedPage(new.data)
                same_key = prev is not None and prev[0] == entry[0]
                level.append((entry if same_key else (entry[0], LOW_RID), f.page_no))
            leaf.insert_at(leaf.n_slots, rec)
            prev = entry
        if leaf is None:
            return cls.create(pool)
        pool.unpin(f.page_no, dirty=True)
        while len(level) > 1:  # a node: its first child in next, a slot for each other
            upper, f, node = [], None, None
            for first, child in level:
                rec = tree._inner_rec(first, child)
                if node is None or _used(node) + len(rec) + SLOT > limit:
                    if node is not None:
                        pool.unpin(f.page_no, dirty=True)
                    f = pool.new_page(INNER)
                    node = SlottedPage(f.data)
                    node.next = child
                    upper.append((first, f.page_no))
                else:
                    node.insert_at(node.n_slots, rec)
            pool.unpin(f.page_no, dirty=True)
            level = upper
        return level[0][1]

    # ------------------------------------------------------------- checks
    def check(self) -> list[str]:
        """Check the invariants and return the problems found (an empty list: none): each node in order, the
        entries of each subtree between its separators, all leaves at one depth, and the leaf chain linking all
        the leaves from left to right."""
        problems, depths, leaves = [], set(), []

        def walk(no, low, high, depth):
            with self.pool.page(no) as node:
                entries, kind, first_child = self._entries(node), node.kind, node.next
            items = entries if kind == LEAF else [sep for sep, _ in entries]
            if any(a >= b for a, b in zip(items, items[1:])):
                problems.append(f"page {no}: the entries are not increasing")
            for x in items:
                if (low is not None and x < low) or (high is not None and x >= high):
                    problems.append(f"page {no}: {x} is not in [{low}, {high})")
            if kind == LEAF:
                depths.add(depth)
                leaves.append(no)
                return
            children = [first_child] + [c for _, c in entries]
            bounds = [low] + items + [high]
            for j, c in enumerate(children):
                walk(c, bounds[j], bounds[j + 1], depth + 1)

        walk(self.root, None, None, 0)
        if len(depths) > 1:
            problems.append(f"the leaves are not all at one depth: depths {sorted(depths)}")
        chain, loop = self._leaf_chain(len(leaves))
        if loop:
            problems.append("the leaf chain has a cycle (a leaf's next points back to a leaf already passed)")
        elif chain != leaves:
            problems.append("the leaf chain does not visit the leaves in the tree's left-to-right order")
        return problems

    def _leaf_chain(self, limit: int) -> tuple[list, bool]:
        """Follow the leaf chain and return (the page numbers passed, whether there was a cycle). It stops at a
        page already passed, or after more than limit leaves."""
        chain, seen, no = [], set(), self._leftmost_leaf()
        while no != NONE:
            if no in seen or len(chain) > limit:
                return chain, True
            seen.add(no)
            chain.append(no)
            with self.pool.page(no) as leaf:
                no = leaf.next
        return chain, False

    def dump(self, show=None) -> str:
        """Draw the tree as text, a level a line: each node is [page number: keys ...]; an inner node lists the
        keys of its separators, a leaf the keys of its entries.

        show(key) says how a key is printed (by default its first column). The last line is the leaf chain."""
        show = show or (lambda key: str(key[0]) if len(key) == 1 else str(key))
        lines, level, depth, n_leaves = [], [self.root], 1, 0
        while level:
            nodes, below = [], []
            for no in level:
                with self.pool.page(no) as node:
                    entries, kind, first = self._entries(node), node.kind, node.next
                if kind == LEAF:
                    n_leaves += 1
                    nodes.append(f"[{no}: " + " ".join(show(k) for k, _ in entries) + "]")
                else:
                    nodes.append(f"[{no}: " + " ".join(show(k) for (k, _), _ in entries) + "]")
                    below += [first] + [c for _, c in entries]
            lines.append(f"level {depth}  " + " ".join(nodes))
            level, depth = below, depth + 1
        chain, loop = self._leaf_chain(n_leaves)
        lines.append("leaf chain  " + " -> ".join(str(no) for no in chain) + (" (a cycle)" if loop else ""))
        return "\n".join(lines)

    def height(self) -> int:
        """The height h: the number of nodes on a path from the root to a leaf."""
        h, no = 1, self.root
        while True:
            with self.pool.page(no) as node:
                if node.kind == LEAF:
                    return h
                no, h = node.next, h + 1

    def stats(self) -> dict:
        """The height, the nodes of each level, the number of entries, and the leaves' average fill."""
        per_level, fills, n, level = [], [], 0, [self.root]
        while level:
            per_level.append(len(level))
            below = []
            for no in level:
                with self.pool.page(no) as node:
                    if node.kind == LEAF:
                        n += node.n_slots
                        fills.append(1 - (node.free_space() + node.holes()) / len(node.data))
                    else:
                        below += [node.next] + [c for _, c in self._entries(node)]
            level = below
        return {"height": len(per_level), "nodes_per_level": per_level, "entries": n,
                "leaf_fill": round(sum(fills) / len(fills), 3)}
