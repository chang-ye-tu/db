"""Pager: a database file is an array of pages; it reads and writes whole pages by number and counts them.

The I/O cost model of Chapter 6. The file is opened unbuffered, so each write is one system call that hands
the page to the operating system's page cache; sync (os.fsync), when enabled, guarantees the write has
reached the device (Appendix C, files and fsync).

Inputs: page_size >= 1 (the slotted pages of minidb.page need 18 to 65,535); page numbers from 0 to
n_pages - 1 for read, and below 2**32 - 1, the page number that page headers use for "none" (NONE).
read outside the file raises IndexError; allocate past the last page number raises OverflowError. The file
is a regular file, whose read returns every byte asked for that it has: peek takes a short read for its end.
"""

import os
from pathlib import Path

from .page import NONE, PAGE_SIZE


class Pager:
    """A database file: reads and writes whole pages by number, and counts reads,
    writes and syncs."""

    def __init__(self, path, page_size: int = PAGE_SIZE, fsync: bool = True):
        if page_size < 1:
            raise ValueError(f"the page size must be positive, got {page_size}")
        self.path, self.page_size, self.fsync = Path(path), page_size, fsync
        self.path.touch()
        self.file = open(self.path, "r+b", buffering=0)    # no buffer in the program
        self.n_pages = self.path.stat().st_size // page_size
        self.reads = self.writes = self.syncs = 0

    def read(self, page_no: int) -> bytes:
        """Read page page_no (one I/O)."""
        if not 0 <= page_no < self.n_pages:
            raise IndexError(f"no page {page_no} (the file has {self.n_pages} pages)")
        self.reads += 1
        return self.peek(page_no)

    def peek(self, page_no: int) -> bytes:
        """Read page page_no without counting it (Chapter 9: finding the largest page LSN on reopening)."""
        self.file.seek(page_no * self.page_size)
        return self.file.read(self.page_size).ljust(self.page_size, b"\0")   # a page never written is zeros

    def write(self, page_no: int, data: bytes) -> None:
        """Write a whole page to page page_no (one I/O); to guarantee storage, sync with fsync enabled."""
        assert len(data) == self.page_size
        self.writes += 1
        self.file.seek(page_no * self.page_size)
        view = memoryview(data)
        while view:  # an unbuffered write may write less
            view = view[self.file.write(view):]
        self.n_pages = max(self.n_pages, page_no + 1)

    def allocate(self) -> int:
        """Reserve a page at the end of the file and return its number; the caller
        writes it."""
        if self.n_pages >= NONE:
            raise OverflowError(f"no page numbers left: page {NONE} would mean 'none'")
        page_no = self.n_pages
        self.n_pages += 1
        return page_no

    def extend(self, page_no: int) -> None:
        """Make page page_no exist (Chapter 9's recovery: a page the log allocated but the file lacks)."""
        self.n_pages = max(self.n_pages, page_no + 1)

    def sync(self) -> None:
        """Write the operating system's cached pages of this file to the device (fsync)."""
        if self.fsync:
            os.fsync(self.file.fileno())
        self.syncs += 1

    def close(self, sync: bool = True) -> None:
        if sync:
            self.sync()
        self.file.close()
