"""Pages: fixed-size byte arrays that hold records in the slotted-page format.

The slotted page of Chapter 6. A 13-byte header (big-endian):

    kind   B   the kind of page: HEAP (a data page), LEAF (a leaf of a B+ tree), INNER (an inner node)
    n      H   the number of slots
    start  H   where the records begin; records are placed from the end of the page backward
    next   I   HEAP: the next page; LEAF: the leaf to the right; INNER: the leftmost child; NONE if none
    lsn    I   the log sequence number of the last change to the page (Chapter 9)

After the header comes the slot array, 4 bytes a slot: (position, length); length 0 means an empty slot.

Data pages and index pages share the format and differ in how they use slots:
  * a data page's slot number is part of a row's address, so it must stay: deleting only empties the
    slot (insert, delete, compact);
  * an index page keeps its slots in key order, so inserting and removing move the slot array
    (insert_at, remove_at).

Inputs: a page has from 18 bytes (a header, one slot, one byte) to 65,535 bytes (the 2-byte fields of the
header and the slots), else ValueError; a record has at least 1 byte (length 0 marks an empty slot), else
ValueError; delete takes a slot of the slot array, else IndexError. insert and insert_at raise PageFullError
(a ValueError) when a record does not fit even after compaction, and leave the page unchanged; put
(Chapter 9) may have emptied slot i, compacted the page and dropped the empty slots at the end before it
raises. insert_at and remove_at (Chapter 7) take 0 <= i <= n and 0 <= i < n and do not check them.
"""

import struct

PAGE_SIZE = 4096
HEAP, LEAF, INNER = 1, 2, 3
NONE = 0xFFFFFFFF                      # "no next page"

_HEADER = struct.Struct(">BHHII")
_SLOT = struct.Struct(">HH")
HEADER, SLOT = _HEADER.size, _SLOT.size
EMPTY_SLOT = bytes(SLOT)               # an empty slot: (position, length) = (0, 0)
MIN_PAGE, MAX_PAGE = HEADER + SLOT + 1, 0xFFFF
_FIELDS = [(0, struct.Struct(">B")), (1, struct.Struct(">H")), (3, struct.Struct(">H")),
           (5, struct.Struct(">I")), (9, struct.Struct(">I"))]   # where each header field is, and its format


class PageFullError(ValueError):
    """The record does not fit in the page, even after compaction; insert and insert_at leave the page
    unchanged, put may not (see the top of this file)."""


class SlottedPage:
    """A slotted page: wraps a bytearray and changes it in place (no copy)."""

    def __init__(self, data: bytearray):
        self.data = data

    @classmethod
    def new(cls, kind: int, size: int = PAGE_SIZE) -> "SlottedPage":
        if not MIN_PAGE <= size <= MAX_PAGE:
            raise ValueError(f"a page has {MIN_PAGE} to {MAX_PAGE} bytes, got {size}")
        data = bytearray(size)
        _HEADER.pack_into(data, 0, kind, 0, size, NONE, 0)
        return cls(data)

    # ------------------------------------------------------------- header
    def _get(self, field: int) -> int:
        offset, fmt = _FIELDS[field]
        return fmt.unpack_from(self.data, offset)[0]

    def _set(self, field: int, value: int) -> None:
        offset, fmt = _FIELDS[field]
        fmt.pack_into(self.data, offset, value)

    kind = property(lambda self: self._get(0))
    n_slots = property(lambda self: self._get(1))
    start = property(lambda self: self._get(2))
    next = property(lambda self: self._get(3), lambda self, v: self._set(3, v))
    lsn = property(lambda self: self._get(4), lambda self, v: self._set(4, v))

    # ------------------------------------------------------------- slots
    def slot(self, i: int) -> tuple[int, int]:
        """Slot i's (position, length)."""
        return _SLOT.unpack_from(self.data, HEADER + i * SLOT)

    def _set_slot(self, i: int, pos: int, length: int) -> None:
        _SLOT.pack_into(self.data, HEADER + i * SLOT, pos, length)

    def free_space(self) -> int:
        """The free bytes between the slot array and the records."""
        return self.start - (HEADER + self.n_slots * SLOT)

    def holes(self) -> int:
        """The bytes left by deletions and not yet compacted."""
        used = sum(self.slot(i)[1] for i in range(self.n_slots))
        return len(self.data) - self.start - used

    def get(self, i: int) -> bytes | None:
        """Slot i's record; None for an empty slot or a slot that does not exist."""
        if not 0 <= i < self.n_slots:
            return None
        pos, length = self.slot(i)
        return bytes(self.data[pos:pos + length]) if length else None

    def records(self) -> list[tuple[int, bytes]]:
        """Every record still there: [(slot number, bytes), ...], by slot number."""
        return [(i, rec) for i in range(self.n_slots) if (rec := self.get(i)) is not None]

    def _place(self, rec: bytes) -> int:
        """Put the record just before the records and return its position; the caller has checked that it fits."""
        pos = self.start - len(rec)
        self.data[pos:pos + len(rec)] = rec
        self._set(2, pos)
        return pos

    # ------------------------------------------------- data pages: slot numbers stay
    def _empty_slot(self) -> int | None:
        """The first empty slot, or None. Looks in the slot array for 4 zero bytes aligned with a slot."""
        slots = bytes(self.data[HEADER:HEADER + self.n_slots * SLOT])
        i = slots.find(EMPTY_SLOT)
        while i != -1 and i % SLOT:
            i = slots.find(EMPTY_SLOT, i + 1)
        return None if i == -1 else i // SLOT

    def insert(self, rec: bytes) -> int:
        """Insert a record and return its slot number; reuse the empty slot with the
        smallest number first. Compacts when the free space is short; raises
        PageFullError if it still does not fit."""
        if not rec:
            raise ValueError("a record has at least 1 byte")
        n = self.n_slots
        empty = self._empty_slot()
        need = len(rec) + (0 if empty is not None else SLOT)
        if self.free_space() < need:
            if self.free_space() + self.holes() < need:
                raise PageFullError(f"a record of {len(rec)} bytes does not fit")
            self.compact()
        pos = self._place(rec)
        if empty is None:
            empty = n
            self._set(1, n + 1)
        self._set_slot(empty, pos, len(rec))
        return empty

    def delete(self, i: int) -> None:
        """Delete: only mark slot i empty; its record becomes a hole and no other slot
        number changes."""
        if not 0 <= i < self.n_slots:
            raise IndexError(f"no slot {i} (the page has {self.n_slots})")
        self._set_slot(i, 0, 0)

    def compact(self) -> None:
        """Compaction: move the records, by decreasing position, to the end of the page with no gaps, and
        update their slots and the start of the records; slot numbers stay, and empty slots stay (0, 0)."""
        live = sorted(((self.slot(i)[0], i) for i in range(self.n_slots) if self.slot(i)[1]),
                      reverse=True)                  # start with the record nearest the end
        end = len(self.data)
        for pos, i in live:
            length = self.slot(i)[1]
            rec = bytes(self.data[pos:pos + length])
            end -= length
            self.data[end:end + length] = rec        # no unmoved record is overwritten
            self._set_slot(i, end, length)
        self._set(2, end)

    def put(self, i: int, rec: bytes | None) -> None:
        """Put back (Chapter 9's recovery): set slot i to rec (None empties it), adding empty slots if needed.

        Redoing an insert or undoing a delete must bring the record back to the slot that the log names.
        When it does not fit after compaction, the empty slots at the end of the slot array after slot i are
        dropped first: an insert later in the same transaction may have lengthened the slot array, and once
        that insert is undone its empty slot takes space (Chapter 9 shows that an undo always fits)."""
        if rec is not None and len(rec) == 0:
            raise ValueError("a record has at least 1 byte")
        n = self.n_slots
        if i < n:
            self._set_slot(i, 0, 0)                  # the old record becomes a hole first
        if rec is None:
            return
        need = len(rec) + max(0, i + 1 - n) * SLOT
        if self.free_space() < need:
            self.compact()
            if self.free_space() < need:
                keep = max([i + 1] + [k + 1 for k in range(n) if self.slot(k)[1]])
                if keep < n:                         # an empty slot at the end is no row's address
                    self._set(1, keep)
                    n = keep
                    need = len(rec)
                if self.free_space() < need:
                    raise PageFullError(f"a record of {len(rec)} bytes does not fit")
        for k in range(n, i + 1):                    # add empty slots
            self._set_slot(k, 0, 0)
        self._set(1, max(n, i + 1))
        self._set_slot(i, self._place(rec), len(rec))

    # ------------------------------------------------- index pages: slots in key order
    def insert_at(self, i: int, rec: bytes) -> None:
        """Insert the record at position i of the slot array; the slots from i on
        move one place back.

        Raises PageFullError if it does not fit even after compaction."""
        if not rec:
            raise ValueError("a record has at least 1 byte")
        if self.free_space() < len(rec) + SLOT:
            if self.free_space() + self.holes() < len(rec) + SLOT:
                raise PageFullError(f"a record of {len(rec)} bytes does not fit")
            self.compact()
        n = self.n_slots
        a, b = HEADER + i * SLOT, HEADER + n * SLOT
        self.data[a + SLOT:b + SLOT] = self.data[a:b]  # move the slots back by one
        pos = self._place(rec)
        self._set(1, n + 1)
        self._set_slot(i, pos, len(rec))

    def remove_at(self, i: int) -> None:
        """Remove slot i; the slots after it move one place forward, and its record
        becomes a hole."""
        n = self.n_slots
        a, b = HEADER + (i + 1) * SLOT, HEADER + n * SLOT
        self.data[a - SLOT:b - SLOT] = self.data[a:b]
        self._set(1, n - 1)

    def clear(self) -> None:
        """Empty every slot and record, keeping kind, next and lsn (a B+ tree split rewrites a page this way)."""
        self._set(1, 0)
        self._set(2, len(self.data))

    def fits(self, rec: bytes) -> bool:
        """Whether the free space and the holes hold this record and a new slot (the heap file's placement)."""
        need, free = len(rec) + SLOT, self.free_space()
        return free >= need or free + self.holes() >= need


def picture(page: SlottedPage, width: int = 64) -> str:
    """Draw a page as characters: H header, s slots, . free, x holes, a digit for the record of that slot."""
    n, start = page.n_slots, page.start
    cells = ["."] * len(page.data)
    cells[:HEADER] = "H" * HEADER
    cells[HEADER:HEADER + n * SLOT] = "s" * (n * SLOT)
    cells[start:] = "x" * (len(page.data) - start)
    for i in range(n):
        pos, length = page.slot(i)
        if length:
            cells[pos:pos + length] = str(i % 10) * length
    text = "".join(cells)
    return "\n".join(text[k:k + width] for k in range(0, len(text), width))
