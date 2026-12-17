"""Heap files: a table's rows live in a chain of heap pages, linked by the "next" of each page's header
(a singly linked list, Appendix B).

Chapter 6: a row's RID (row identifier) is (page number, slot number). A new record goes into the last
page, and when it does not fit, a new page is allocated and chained at the end.

Chapter 9: when the transaction txn is not None, every change writes a log record and puts its log sequence
number in the changed page's lsn (the page LSN):
  insert  {rid, after}         put a row at rid
  delete  {rid, before}        delete the row at rid
  newpage {prev, page}         allocate a new page and chain it after prev
apply writes one log record's effect straight onto the pages; redo and undo both use it.

Inputs: rows that the schema's check accepts (else its ValueError or TypeError) and whose record, with a
slot, fits an empty page (else PageFullError, before anything is written); RIDs of this heap file. delete
of a RID whose slot is empty raises KeyError. One thread at a time (Chapter 9 adds the locks), and one
HeapFile object for each heap file, as the catalog keeps: each object caches the number of its last page.
"""

from .buffer import BufferPool
from .page import HEADER, HEAP, NONE, SLOT, PageFullError, SlottedPage
from .record import Schema

RID = tuple[int, int]


class HeapFile:
    """A heap file: slotted pages in a chain; a new row goes into the last page; a RID is (page, slot)."""

    def __init__(self, pool: BufferPool, first_page: int, schema: Schema, name: str = "", wal=None):
        self.pool, self.first, self.schema, self.name, self.wal = pool, first_page, schema, name, wal
        self._last = None                            # the last page of the chain; found when first needed

    @staticmethod
    def create(pool: BufferPool) -> int:
        """Allocate the first page of an empty table and return its number."""
        f = pool.new_page(HEAP)
        pool.unpin(f.page_no)
        return f.page_no

    # ------------------------------------------------------------- reading
    def page_numbers(self):
        """The page numbers, in the order of the chain."""
        no = self.first
        while no != NONE:
            with self.pool.page(no) as p:
                nxt = p.next
            yield no
            no = nxt

    def scan(self):
        """Full table scan: yield (RID, row) in order. Each page is read once: its rows
        are taken, and its next page noted, before the page is released."""
        no = self.first
        while no != NONE:
            with self.pool.page(no) as p:
                rows = [((no, i), self.schema.decode(rec)) for i, rec in p.records()]
                nxt = p.next
            yield from rows
            no = nxt

    def get(self, rid: RID) -> tuple | None:
        """The row at a RID; None if its slot is empty."""
        with self.pool.page(rid[0]) as p:
            rec = p.get(rid[1])
        return None if rec is None else self.schema.decode(rec)

    # ------------------------------------------------------------- writing
    def insert(self, values: tuple, txn=None) -> RID:
        """Check the values and the record's length, put the row into the last page (or a
        new page chained after it), and return its RID."""
        values = self.schema.check(tuple(values))
        rec = self.schema.encode(values)
        self._check_fits(rec)
        no = self._last_page()
        with self.pool.page(no, dirty=True) as p:
            if p.fits(rec):
                slot = p.insert(rec)
                self._log([p], txn, "insert", rid=[no, slot], after=list(values))
                return no, slot
        f = self.pool.new_page(HEAP)                 # it does not fit: chain a new page
        try:
            with self.pool.page(no, dirty=True) as tail:
                tail.next = f.page_no
                self._log([tail, SlottedPage(f.data)], txn, "newpage",
                          prev=no, page=f.page_no)
            p = SlottedPage(f.data)
            slot = p.insert(rec)
            self._log([p], txn, "insert", rid=[f.page_no, slot], after=list(values))
        finally:
            self.pool.unpin(f.page_no, dirty=True)
        self._last = f.page_no
        return f.page_no, slot

    def delete(self, rid: RID, txn=None) -> tuple:
        """Delete the row at a RID and return its values; KeyError if there is no row there."""
        with self.pool.page(rid[0], dirty=True) as p:
            rec = p.get(rid[1])
            if rec is None:
                raise KeyError(f"no record at {rid}")
            old = self.schema.decode(rec)
            p.delete(rid[1])
            self._log([p], txn, "delete", rid=list(rid), before=list(old))
        return old

    def update(self, rid: RID, values: tuple, txn=None) -> RID:
        """Change a row: delete the old one, insert the new one; return the new RID (it may differ). The new
        row is checked as insert checks it first; if it fails, the exception leaves the old row in place."""
        rec = self.schema.encode(self.schema.check(tuple(values)))
        self._check_fits(rec)
        self.delete(rid, txn)
        return self.insert(values, txn)

    # ------------------------------------------------------------- internal
    def _check_fits(self, rec: bytes) -> None:
        """A record with its slot must fit an empty page: the engine has no overflow pages."""
        if len(rec) + SLOT > self.pool.pager.page_size - HEADER:
            raise PageFullError(f"a record of {len(rec)} bytes does not fit even an empty page "
                                "(the engine has no overflow pages)")

    def _last_page(self) -> int:
        if self._last is None:
            for no in self.page_numbers():
                self._last = no
        return self._last

    def _log(self, pages, txn, kind, **fields) -> None:
        if txn is None or self.wal is None:
            return
        rec = self.wal.append(txn.id, kind, table=self.name, **fields)
        txn.records.append(rec)
        for p in pages:
            p.lsn = rec["lsn"]

    # ------------------------------------------------------------- recovery
    def apply(self, rec: dict) -> None:
        """Write one log record's effect onto the pages, without logging. A page whose
        lsn is not less than the record's already has the effect (it was written back
        before the crash) and is left alone."""
        lsn = rec["lsn"]
        if rec["type"] == "newpage":
            self.pool.pager.extend(rec["page"])      # the new page may not be in the file yet
            with self.pool.page(rec["page"], dirty=True) as p:
                if p.lsn < lsn:
                    p.data[:] = SlottedPage.new(HEAP, len(p.data)).data
                    p.lsn = lsn
            with self.pool.page(rec["prev"], dirty=True) as p:
                if p.lsn < lsn:
                    p.next, p.lsn = rec["page"], lsn
            self._last = None
            return
        no, slot = rec["rid"]
        with self.pool.page(no, dirty=True) as p:
            if p.lsn < lsn:
                after = rec["after"] if rec["type"] == "insert" else None
                p.put(slot, None if after is None else self.schema.encode(tuple(after)))
                p.lsn = lsn
