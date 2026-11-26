"""External merge sort: sorting data larger than memory.

The ExternalSort of Chapter 7, with the cost the chapter proves. With N pages of data and B pages of memory:

  * pass 0 reads B pages at a time, sorts them in memory and writes them as a run: ceil(N/B) runs;
  * each merge pass merges B - 1 runs into one (B - 1 pages of input buffers, 1 page of output buffer):
    ceil(log_{B-1} ceil(N/B)) passes;
  * every pass reads and writes N pages, except that the last one hands its rows to the next operator without
    writing them back; with the first reading of the data, N(2 ceil(log_{B-1} ceil(N/B)) + 1) pages in all.

These counts hold for rows of one length, as in the chapter's proposition. With rows of different lengths a
run is packed into pages again after its rows are sorted (and again by each merge), so it may take a
different number of pages than it was read from, and a pass may read and write a different number than N.

The runs live in a temporary file of slotted pages, read and written through a Pager, so the pages read and
written are counted exactly. Rows are encoded with AnyRow by default (each value carries its type: the sorter
does not know the columns beforehand), or with a table's Schema.

Inputs: memory_pages >= 3 (two input pages and one output page when merging), else ValueError; rows that the
codec encodes (else its ValueError or TypeError) into a record that fits an empty page with its slot (else
PageFullError); key, a function of a row whose values compare with each other. An ExternalSort sorts once: a
second sort raises RuntimeError. Rows with equal keys come out in their input order (the sort is stable).
"""

import tempfile
from pathlib import Path

from .page import HEAP, PAGE_SIZE, SlottedPage
from .pager import Pager
from .record import AnyRow

_END = object()                   # marks the end of a run


class ExternalSort:
    """ExternalSort: pass 0 writes the runs, then MergeK merges B - 1 runs at a time, pass after pass."""

    def __init__(self, key, memory_pages: int, page_size: int = PAGE_SIZE, codec=None):
        if memory_pages < 3:
            raise ValueError("memory_pages must be at least 3: two input pages and one output page when merging")
        self.key, self.B, self.page_size = key, memory_pages, page_size
        self.codec = codec or AnyRow()
        self.input_pages = 0        # the pages read in pass 0, that is, N
        self.runs_after_pass = []   # the number of runs after each pass that writes
        self.used = False           # an object sorts once: its runs are deleted afterwards, and stats() is of that sort
        self._tmp = tempfile.TemporaryDirectory(prefix="minidb-sort-")
        self.pager = Pager(Path(self._tmp.name) / "runs", page_size)

    def sort(self, rows):
        """Generate the rows of rows in the order of key; rows may be any iterable (an operator below, say)."""
        if self.used:
            raise RuntimeError("this ExternalSort has already sorted once; make a new ExternalSort for each sort")
        self.used = True
        try:
            runs = []
            for load, pages, more in self._memory_loads(rows):
                self.input_pages += pages
                if not runs and not more:            # it fits in memory: no run is written
                    yield from load
                    return
                runs.append(self._write_run(load))   # written before the next load is read: one load in memory at a time
            if not runs:
                return
            self.runs_after_pass.append(len(runs))
            k = self.B - 1
            while len(runs) > k:                     # the passes before the last: their results are written back
                runs = [self._write_run(self._merge(runs[i:i + k])) for i in range(0, len(runs), k)]
                self.runs_after_pass.append(len(runs))
            yield from self._merge(runs)             # the last pass: the rows are handed on
        finally:
            self.close()

    def stats(self) -> dict:
        """The pages read and written: N (read in pass 0), the reads and writes of runs, the runs after each pass
        and the total I/O."""
        return {"N": self.input_pages, "B": self.B, "runs_after_pass": self.runs_after_pass,
                "passes": len(self.runs_after_pass) + 1,
                "run_reads": self.pager.reads, "run_writes": self.pager.writes,
                "total_io": self.input_pages + self.pager.reads + self.pager.writes}

    def close(self) -> None:
        """Close and delete the temporary file of the runs."""
        if not self.pager.file.closed:
            self.pager.close(sync=False)
            self._tmp.cleanup()

    # ------------------------------------------------------------- pass 0
    def _memory_loads(self, rows):
        """Pass 0: read rows of at most B pages at a time (counted as slotted pages), and
        give out (this load, sorted; its pages; whether rows remain)."""
        load, page, pages = [], SlottedPage.new(HEAP, self.page_size), 1
        for row in rows:
            rec = self.codec.encode(row)
            if not page.fits(rec):
                if pages == self.B:  # memory is full: this row goes to the next load
                    yield sorted(load, key=self.key), pages, True
                    load, pages = [], 0
                page, pages = SlottedPage.new(HEAP, self.page_size), pages + 1
            page.insert(rec)
            load.append(row)
        if load:
            yield sorted(load, key=self.key), pages, False

    # ------------------------------------------------------------- reading and writing runs
    def _write_run(self, rows) -> list[int]:
        """Write sorted rows as a run and return its page numbers; one page of memory is the output buffer."""
        pages, page = [], SlottedPage.new(HEAP, self.page_size)
        for row in rows:
            rec = self.codec.encode(row)
            if not page.fits(rec):
                pages.append(self._write_page(page))
                page = SlottedPage.new(HEAP, self.page_size)
            page.insert(rec)
        if page.n_slots:
            pages.append(self._write_page(page))
        return pages

    def _write_page(self, page: SlottedPage) -> int:
        no = self.pager.allocate()
        self.pager.write(no, page.data)
        return no

    def _read_run(self, pages: list[int]):
        """Read the pages of a run in order; the run takes one page of memory at a time."""
        for no in pages:
            page = SlottedPage(bytearray(self.pager.read(no)))
            for _, rec in page.records():
                yield self.codec.decode(rec)

    # ------------------------------------------------------------- merging
    def _merge(self, runs: list[list[int]]):
        """Merge sorted runs: each time, give out the smallest of the runs' current
        first rows.

        Of equal keys, the row of the earlier run goes first, so the sort is stable."""
        streams = [self._read_run(r) for r in runs]
        heads = [next(s, _END) for s in streams]
        while True:
            live = [i for i, h in enumerate(heads) if h is not _END]
            if not live:
                return
            i = min(live, key=lambda j: self.key(heads[j]))
            yield heads[i]
            heads[i] = next(streams[i], _END)
