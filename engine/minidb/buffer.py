"""Buffer pool: memory holds at most capacity pages; a page that is not in memory is read from the file, and
when memory is full, LRU evicts the page requested longest ago among those not pinned; a changed (dirty)
page is written back before it is evicted.

Chapter 6. The order of use is a doubly linked list (Appendix B): the head is the page requested most
recently, the tail the page requested longest ago.

Chapter 9: before a dirty page is written back, the log up to its page LSN must be on the device (the WAL
rule), so the write-back calls wal.flush(the page's lsn) first. The pool may evict a page with changes of a
transaction that has not committed (steal), and does not write pages back at commit (no-force).

fetch, new_page, unpin, flush_all and drop_all run holding the pool's latch (@latched), and page pins and
unpins through fetch and unpin, so that threads (Chapter 9) see a consistent page table; the latch does not
protect a page's content, which the caller changes while it holds the pin.

Inputs: capacity >= 2 (else ValueError); page numbers of the pager's file; unpin only of a pinned page
(else AssertionError, or KeyError when the page is not in the pool). When all frames are pinned, only a request
that needs a new frame raises RuntimeError.
"""

import functools
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field

from .page import SlottedPage
from .pager import Pager


@dataclass(eq=False)
class Frame:
    """A frame of the buffer pool: the page number, the content, the pin count, dirty,
    and its neighbours in the LRU list."""
    page_no: int
    data: bytearray
    pins: int = 0
    dirty: bool = False
    prev: "Frame | None" = field(default=None, repr=False)   # the next more recent frame
    next: "Frame | None" = field(default=None, repr=False)   # the next less recent frame


class LRUList:
    """The LRU list: a doubly linked list; head is the frame requested most recently, tail the one
    requested longest ago."""

    def __init__(self):
        self.head: Frame | None = None
        self.tail: Frame | None = None

    def push_front(self, f: Frame) -> None:
        f.prev, f.next = None, self.head
        if self.head is not None:
            self.head.prev = f
        self.head = f
        if self.tail is None:
            self.tail = f

    def remove(self, f: Frame) -> None:
        if f.prev is not None:
            f.prev.next = f.next
        else:
            self.head = f.next
        if f.next is not None:
            f.next.prev = f.prev
        else:
            self.tail = f.prev
        f.prev = f.next = None

    def touch(self, f: Frame) -> None:
        """f was just requested: move it to the head."""
        self.remove(f)
        self.push_front(f)

    def victim(self) -> Frame | None:
        """From the tail toward the head, the first frame that is not pinned; None if every frame is
        pinned (or the list is empty)."""
        # Exercise U06-B: victim, LRU's choice of a page to evict (see this chapter's exercise set)
        raise NotImplementedError("exercise U06-B: victim, LRU's choice of a page to evict")


def latched(method):
    """Run the method holding the pool's latch (Chapter 9)."""
    @functools.wraps(method)
    def run(self, *args, **kwargs):
        with self.latch:
            return method(self, *args, **kwargs)
    return run


class BufferPool:
    """A buffer pool: at most capacity pages in memory; LRU evicts a page that is not pinned."""

    def __init__(self, pager: Pager, capacity: int, wal=None):
        if capacity < 2:                            # a heap file chaining a page, or a B+ tree splitting, pins two
            raise ValueError(f"a buffer pool needs at least 2 frames, got {capacity}: chaining a page or "
                             "splitting a node pins two pages at once")
        self.pager, self.capacity, self.wal = pager, capacity, wal
        self.frames: dict[int, Frame] = {}          # page number -> Frame (the page table)
        self.lru = LRUList()
        self.hits = self.misses = 0
        self.latch = threading.RLock()              # protects the frames and the page table (Chapter 9)

    @latched
    def fetch(self, page_no: int) -> Frame:
        """Request a page: get it and pin it; it must be unpinned after use."""
        f = self.frames.get(page_no)
        if f is not None:
            self.hits += 1
            self.lru.touch(f)
        else:
            self.misses += 1
            self._make_room()
            f = Frame(page_no, bytearray(self.pager.read(page_no)))
            self.frames[page_no] = f
            self.lru.push_front(f)
        f.pins += 1
        return f

    @latched
    def new_page(self, kind: int) -> Frame:
        """Request a new page: allocate it, initialized, pinned and dirty."""
        self._make_room()
        page_no = self.pager.allocate()
        f = Frame(page_no, SlottedPage.new(kind, self.pager.page_size).data, pins=1, dirty=True)
        self.frames[page_no] = f
        self.lru.push_front(f)
        return f

    @latched
    def unpin(self, page_no: int, dirty: bool = False) -> None:
        """Release a page: one pin fewer; dirty=True says it was changed and must be written back."""
        f = self.frames[page_no]
        assert f.pins > 0, f"page {page_no} is not pinned"
        f.pins -= 1
        f.dirty = f.dirty or dirty

    @contextmanager
    def page(self, page_no: int, dirty: bool = False):
        """with pool.page(no) as p: ... pins and unpins by itself; pass dirty=True to
        change the page."""
        f = self.fetch(page_no)
        try:
            yield SlottedPage(f.data)
        finally:
            self.unpin(page_no, dirty)

    def _make_room(self) -> None:
        if len(self.frames) < self.capacity:
            return
        victim = self.lru.victim()
        if victim is None:
            raise RuntimeError("every frame is pinned: no page can be evicted")
        self.lru.remove(victim)
        del self.frames[victim.page_no]
        if victim.dirty:
            self._write_back(victim)

    def _write_back(self, f: Frame) -> None:
        if self.wal is not None:
            self.wal.flush(SlottedPage(f.data).lsn)   # the WAL rule: the log first
        self.pager.write(f.page_no, f.data)
        f.dirty = False

    @latched
    def flush_all(self) -> None:
        """Write every dirty page back (at a checkpoint and on closing)."""
        for f in self.frames.values():
            if f.dirty:
                self._write_back(f)

    @latched
    def drop_all(self) -> None:
        """Simulate a crash: every page in memory is gone, with the changes not written back."""
        self.frames.clear()
        self.lru = LRUList()

    def stats(self) -> dict:
        return {"hits": self.hits, "misses": self.misses,
                "reads": self.pager.reads, "writes": self.pager.writes}
