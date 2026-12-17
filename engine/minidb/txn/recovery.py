"""Recovery after a crash (Chapter 9): redo every change in the log, then undo the transactions that did not
finish.

The algorithm is the recovery algorithm of DSC, with two ideas of ARIES, page LSNs and compensation log records
(CLRs):
  1. Redo (repeating history): from the last checkpoint on, redo each change (CLRs too) onto its page; a page
     whose LSN is not less than the record's has the change already and is left alone (HeapFile.apply).
     Meanwhile, find the transactions with neither a commit nor an abort record: the losers.
  2. Undo: from the end of the log backward, undo each change of a loser, writing a CLR for it; a record that a
     CLR has undone already is skipped; at a loser's begin record, write abort and drop it from the losers.
Changes to indexes are not logged (to keep the engine simple): after recovery, Database rebuilds the indexes
from the heaps.

Premises: the hypotheses (a)-(g) of Chapter 9's theorem on the correctness of recovery. Outside them, what
recovery leaves is not specified.
  (a) the log read after a crash is a prefix of the records appended to it, in order, and contains every record
      that a returned flush wrote (WAL.records, in the crash model of Appendix C);
  (b) each page of a heap file is changed in LSN order, each change made while the page is pinned and setting
      the page's LSN to its record's (Database's latch and the pins see to it);
  (c) no statement changes pages during a checkpoint;
  (d) since the log last started again, only logged operations have changed the tables. DDL and Database.load
      are not logged: each ends with a checkpoint that starts the log again, and a crash in the middle of one
      leaves the tables it changes unspecified;
  (e) the locks are on whole tables and the transactions follow rigorous two-phase locking (txn/lock.py; not
      with Database(locking=False));
  (f) the engine logs ahead of writing (the two rules in txn/wal.py), and crashes follow Appendix C's model;
  (g) the log starts again durably (the new file synced before the rename, its directory after), and on
      reopening the new LSNs continue after the largest LSN in the log and in the data file.
Inputs: records, the log as WAL.records reads it; heap_of(name), the HeapFile of the table name; wal, the WAL
that undo writes CLRs and abort records to.
"""

UPDATES = ("insert", "delete", "newpage")


def compensate(wal, heap, rec: dict, txn: int) -> dict:
    """Undo one insert or delete: write a CLR that does the opposite and apply it to
    the page. Returns the CLR."""
    if rec["type"] == "insert":
        clr = wal.append(txn, "delete", table=rec["table"], rid=rec["rid"],
                         before=rec["after"], undoes=rec["lsn"])
    else:
        clr = wal.append(txn, "insert", table=rec["table"], rid=rec["rid"],
                         after=rec["before"], undoes=rec["lsn"])
    heap.apply(clr)
    return clr


def redo(records: list, heap_of) -> set:
    """Redo (the first loop of recovery): redo each change after the last checkpoint; return the set of losers."""
    start, losers = 0, set()
    for i, r in enumerate(records):
        if r["type"] == "checkpoint":
            start, losers = i + 1, set(r["active"])
    for r in records[start:]:
        if r["type"] == "begin":
            losers.add(r["txn"])
        elif r["type"] in ("commit", "abort"):
            losers.discard(r["txn"])
        elif r["type"] in UPDATES:
            heap_of(r["table"]).apply(r)
    return losers


def undo(records: list, losers: set, heap_of, wal) -> list:
    """Undo (the second loop of recovery): from the end backward, undo the losers' changes, a CLR for each, and
    write abort at each loser's begin. Returns the CLRs written."""
    done = {r["undoes"] for r in records if "undoes" in r}
    clrs, losers = [], set(losers)
    for r in reversed(records):
        if not losers:
            break
        if r["txn"] not in losers:
            continue
        if r["type"] in ("insert", "delete") and "undoes" not in r and r["lsn"] not in done:
            clrs.append(compensate(wal, heap_of(r["table"]), r, r["txn"]))
        elif r["type"] == "begin":
            wal.append(r["txn"], "abort")
            losers.discard(r["txn"])
    return clrs
