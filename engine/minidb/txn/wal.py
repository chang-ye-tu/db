"""The write-ahead log (WAL).

Chapter 9. The log is a file that only grows at its end (the database file's name with -wal appended), one JSON
record a line, in UTF-8:

    {"lsn": 7, "txn": 2, "type": "insert", "table": "account", "rid": [3, 0], "after": [1, "A", 100]}

Every record has lsn, txn and type; the types and their other fields:
    begin, commit, abort                 a transaction begins, commits, or has been rolled back
    insert      table, rid, after        the row after was put at rid (a RID of Chapter 6, as a list)
    delete      table, rid, before       the row before, at rid, was deleted
    newpage     table, prev, page        page was allocated and chained after prev
    checkpoint  active                   txn 0; the transactions open at the checkpoint, and "shutdown": true
                                         on the checkpoint of a proper close
An insert or delete written while undoing, a compensation log record (CLR), has one more field, undoes: the LSN
of the record it undoes.

The two rules of write-ahead logging (Chapter 9):
  1. before a dirty page is written back, every record with an LSN up to the page's LSN is on the device (the
     buffer pool calls flush(the page's LSN) first);
  2. before COMMIT returns, the log up to the commit record is on the device (commit calls flush()).
append only puts a record into a buffer in memory; flush writes the buffer to the file and fsyncs it, and a
crash loses the buffer. As in the pager, the file is opened unbuffered, so each write is a system call. With
fsync=False, flush stops at the operating system's page cache: enough when only the process crashes (Appendix
C), not when the computer does; the demonstrations use it to save time.

Reading the log (records; also when opening). A line counts only if it ends in a newline, contains no zero
byte, and parses as JSON. Reading stops at the first line that does not count, and the file is cut there; the
cut is synced before anything is appended. By Chapter 9's lemma on the log's prefix, in the crash model of
Appendix C the lines that count are then a prefix of the records written to the file, and this prefix holds
every record that a returned flush wrote: a crash leaves a record cut short without its newline, and a lost
page as zeros.
This module and the pager change files only through their names open and os, which Chapter 9's crash test
(tests/test_crash.py) replaces with a recorder.

Inputs:
  * the fields of a record: None, int, float (inf and nan are written as Infinity and NaN, which json reads
    back), str that UTF-8 can encode, and lists of these; the engine's rows are such lists. append writes the
    line at once, so a value that json cannot write raises TypeError, and a str that UTF-8 cannot encode (a lone
    surrogate) UnicodeEncodeError, and nothing is appended;
  * LSNs are positive integers that strictly increase in the order append gives them. On opening, they
    continue after the last record read and, by continue_after(lsn), after lsn, the largest page LSN of the
    data file; a record lost in a crash is nowhere, so its LSN may be given again;
  * flush(upto): an LSN, or None for the whole buffer; continue_after and restart_from only with an empty
    buffer (else AssertionError);
  * the operating system's calls succeed (after an OSError, the log is not specified).
"""

import json
import os
import threading
from pathlib import Path


def line(rec: dict) -> bytes:
    """A record as a line of the log file."""
    return (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8")


def write_all(file, data: bytes) -> None:
    """Write data to an unbuffered file."""
    view = memoryview(data)
    while view:                                      # an unbuffered write may write less
        view = view[file.write(view):]


class WAL:
    """The write-ahead log: a buffer in memory, and a file on disk that only grows at its end."""

    def __init__(self, path, fsync: bool = True):
        self.path, self.fsync = Path(path), fsync
        self.lock = threading.Lock()                 # the latch that protects the buffer (Chapter 9)
        self.buffer: list[tuple[int, bytes]] = []    # (LSN, line) of the records not yet written
        self.flushes = 0
        durable = self.records()                     # cuts off what does not count, before anything is appended
        self.next_lsn = durable[-1]["lsn"] + 1 if durable else 1
        self.flushed_lsn = self.next_lsn - 1
        self.file = open(self.path, "ab", buffering=0)     # no buffer in the program

    def continue_after(self, lsn: int) -> None:
        """Make every later LSN exceed lsn (on reopening: the largest page LSN of the data file, hypothesis (g)
        of Chapter 9's theorem on recovery)."""
        with self.lock:
            assert not self.buffer
            if lsn >= self.next_lsn:
                self.next_lsn = lsn + 1
                self.flushed_lsn = lsn

    def append(self, txn: int, type: str, **fields) -> dict:
        """Add a record (to the buffer only) and return it, with its LSN."""
        with self.lock:
            rec = {"lsn": self.next_lsn, "txn": txn, "type": type, **fields}
            self.buffer.append((rec["lsn"], line(rec)))  # TypeError before anything changes
            self.next_lsn += 1
            return rec

    def flush(self, upto: int | None = None) -> None:
        """Write the buffer to the file and fsync it. Nothing to do if the record upto is on disk already."""
        with self.lock:
            if not self.buffer or (upto is not None and upto <= self.flushed_lsn):
                return
            write_all(self.file, b"".join(text for _, text in self.buffer))
            if self.fsync:
                os.fsync(self.file.fileno())
            self.flushed_lsn = self.buffer[-1][0]
            self.buffer.clear()
            self.flushes += 1

    def records(self) -> list[dict]:
        """The records on disk: the lines that count, by the rule above. The file is cut
        after the last of them, and the cut synced (if fsync is on)."""
        if not self.path.exists():
            return []
        out, good = [], 0
        with open(self.path, "rb") as f:
            for text in f:                           # split at b"\n" only
                if not text.endswith(b"\n") or b"\0" in text:
                    break
                try:
                    out.append(json.loads(text))
                except ValueError:                   # JSONDecodeError and UnicodeDecodeError
                    break
                good += len(text)
        if good < self.path.stat().st_size:
            with open(self.path, "r+b", buffering=0) as f:
                f.truncate(good)
                if self.fsync:
                    os.fsync(f.fileno())             # synced before anything is appended
        return out

    def restart_from(self, rec: dict) -> None:
        """Start the log again from the checkpoint record rec, when no transaction is open (Chapter 9's
        checkpoint): the records before it are no longer needed. The new file replaces the old one by a rename
        (Appendix C): the new file is synced before the rename, and the directory after it."""
        with self.lock:
            assert not self.buffer
            self.file.close()
            tmp = self.path.with_name(self.path.name + ".tmp")
            with open(tmp, "wb", buffering=0) as f:
                write_all(f, line(rec))
                if self.fsync:
                    os.fsync(f.fileno())             # before the rename, the new file's content is on the device
            os.replace(tmp, self.path)
            if self.fsync:
                fd = os.open(self.path.parent, os.O_RDONLY)
                try:
                    os.fsync(fd)                     # after the rename, the directory's change is too
                finally:
                    os.close(fd)
            self.file = open(self.path, "ab", buffering=0)

    def crash(self) -> None:
        """Simulate a crash: the records in the buffer, not yet written, are lost."""
        with self.lock:
            self.buffer.clear()
            self.file.close()

    def close(self) -> None:
        self.flush()
        self.file.close()
