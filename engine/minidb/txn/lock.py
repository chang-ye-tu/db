"""The lock manager: rigorous two-phase locking, and the detection of deadlocks.

Chapter 9: the engine's table locks, two-phase locking, the wait-for graph and the detection of deadlocks. A
resource is any hashable value; the engine locks whole tables, and a table's resource is ("table", its name).
There are two modes, S (shared, for reading) and X (exclusive, for writing), compatible as in Chapter 5:

          S    X
    S    yes   no
    X     no   no

A transaction keeps every lock it gets until it commits or rolls back, and then releases them all (rigorous
two-phase locking): no other transaction sees its changes before it commits.

A request that cannot be granted waits on a condition variable (Appendix C). While it waits, the wait-for graph
has an edge from its transaction to each transaction that blocks it. When it starts to wait, and each time it
wakes up and must wait again, it looks for a cycle through its transaction: if there is one, there is a
deadlock, its transaction is the victim, and the request raises DeadlockError. A request that has waited
timeout seconds in all and is still blocked then raises TransactionError.

Inputs:
  * transactions: hashable values that can be ordered among themselves (the engine numbers them 1, 2, ...), each
    making one request at a time; at most a few hundred wait at once, as the search for a cycle is recursive,
    one call for each transaction on its path;
    messages print a transaction t as T{t};
  * resources: hashable values (else TypeError); a tuple has at least two items, the second named in the
    message of a timeout, as in ("table", name);
  * modes: S or X (else ValueError);
  * timeout: seconds, from 0 to threading.TIMEOUT_MAX (else ValueError), an int or a float (an int too large
    for a float raises OverflowError); with 0, a request that must wait fails at once, after the check for a
    deadlock.
At the edges of these ranges:
  * a request for a mode the transaction holds already, or a weaker one (S while it holds X), returns at once;
  * S becomes X (an upgrade) only when the transaction is the only holder; until then it waits;
  * the timeout counts to a deadline set when the request starts to wait: waking up does not extend it;
  * release_all for a transaction that holds no lock changes nothing;
  * in a deadlock, only the requester whose wait closes the cycle is the victim; the others go on waiting.
"""

import math
import threading
import time

from ..errors import DeadlockError, TransactionError

S, X = "S", "X"


def compatible(held: str, wanted: str) -> bool:
    """Whether a lock in mode wanted can be granted while another transaction holds the mode held: only S and S."""
    return held == S and wanted == S


def check_timeout(timeout) -> None:
    """A lock timeout is a number of seconds from 0 to threading.TIMEOUT_MAX; anything else raises ValueError, except
    an int too large for a float, which raises OverflowError."""
    if not (isinstance(timeout, (int, float)) and not math.isnan(timeout)
            and 0 <= timeout <= threading.TIMEOUT_MAX):
        raise ValueError(f"the lock timeout must be seconds from 0 to {threading.TIMEOUT_MAX}, got {timeout!r}")


class LockManager:
    """The lock table: which transactions hold each resource, in which mode, and which lock each waiting
    transaction waits for."""

    def __init__(self, timeout: float = 10.0):
        check_timeout(timeout)
        self.cond = threading.Condition()   # the latch of the lock table, and the condition variable to wait on
        self.held: dict = {}                # resource -> {transaction: mode}
        self.waiting: dict = {}             # transaction -> (resource, mode): the lock it waits for
        self.timeout = timeout
        self.log: list = []                 # (transaction, action, resource, mode), for the demonstrations

    def acquire(self, txn, resource, mode: str) -> None:
        """Get a lock, waiting if necessary. Raises DeadlockError if the request closes a
        cycle of waits, and TransactionError if it is still blocked after the timeout."""
        if mode not in (S, X):
            raise ValueError(f"a lock's mode is S or X, not {mode!r}")
        with self.cond:
            mine = self.held.get(resource, {}).get(txn)
            if mine == X or mine == mode:
                return                               # it holds as strong a lock already
            deadline = time.monotonic() + self.timeout   # one deadline for all its wake-ups
            while True:
                if not self.blockers(txn, resource, mode):
                    self.held.setdefault(resource, {})[txn] = mode   # upgrades S to X too
                    self.waiting.pop(txn, None)
                    self.log.append((txn, "lock", resource, mode))
                    return
                first = txn not in self.waiting
                self.waiting[txn] = (resource, mode)
                cycle = self.find_cycle(txn)
                if cycle:
                    del self.waiting[txn]
                    self.log.append((txn, "victim", resource, mode))
                    raise DeadlockError("deadlock: "
                                        + " → ".join(f"T{t}" for t in cycle + [txn])
                                        + f"; T{txn} is the victim")
                if first:
                    self.log.append((txn, "wait", resource, mode))
                left = deadline - time.monotonic()
                if left <= 0 or not self.cond.wait(left):
                    if self.blockers(txn, resource, mode):   # still blocked at the deadline
                        del self.waiting[txn]
                        self.log.append((txn, "timeout", resource, mode))
                        what = resource[1] if isinstance(resource, tuple) else resource
                        raise TransactionError(f"T{txn} waited more than {self.timeout} "
                                               f"seconds for an {mode} lock on {what}")

    def blockers(self, txn, resource, mode: str) -> set:
        """The transactions that block this request: the others that hold resource in a mode incompatible
        with mode."""
        held = self.held.get(resource, {})
        return {t for t, m in held.items() if t != txn and not compatible(m, mode)}

    def release_all(self, txn) -> None:
        """The transaction has ended (committed or rolled back): release all its locks and wake the waiters."""
        with self.cond:
            for resource in list(self.held):
                if self.held[resource].pop(txn, None) is not None:
                    self.log.append((txn, "unlock", resource, None))
                if not self.held[resource]:
                    del self.held[resource]
            self.waiting.pop(txn, None)
            self.cond.notify_all()

    def wait_for_graph(self) -> dict:
        """The wait-for graph: each waiting transaction -> the set of transactions that
        block it."""
        return {t: self.blockers(t, r, m) for t, (r, m) in self.waiting.items()}

    def find_cycle(self, start) -> list | None:
        """Depth-first search along the edges of the wait-for graph from start (Appendix B's search for a
        cycle); a path back to start is a deadlock. Returns the transactions on the cycle, from start, or None
        if no cycle passes through start."""
        graph, path, seen = self.wait_for_graph(), [start], {start}

        def dfs(t):
            for u in sorted(graph.get(t, ())):
                if u == start:
                    return list(path)
                if u not in seen:
                    seen.add(u)
                    path.append(u)
                    found = dfs(u)
                    if found:
                        return found
                    path.pop()
            return None
        return dfs(start)


class NoLocks:
    """No locks at all (Chapter 9: the anomalies that occur without locks; also preparing data in the
    exercises)."""

    def __init__(self):
        self.log: list = []
        self.held: dict = {}
        self.waiting: dict = {}

    def acquire(self, txn, resource, mode) -> None:
        pass

    def release_all(self, txn) -> None:
        pass
