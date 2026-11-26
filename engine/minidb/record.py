"""Records: a row's values encoded as bytes, and read back.

The record format of Chapter 6: a NULL bitmap (one bit a column; column j is bit j % 8 of byte j // 8),
then each value that is not NULL, in column order:

    INTEGER  8 bytes, a signed integer (>q)
    REAL     8 bytes, a floating-point number (>d)
    TEXT     a 2-byte length (>H), then the UTF-8 bytes

Inputs: a schema has at least one column, each INTEGER, REAL or TEXT (else ValueError or TypeError).
Schema.check accepts a row of the schema's length whose values fit their columns: INTEGER in
[-2**63, 2**63), REAL any float or an int within a float's range, TEXT under 2**16 UTF-8 bytes, NULL only
where allowed; otherwise it raises ValueError (count, NOT NULL, range) or TypeError (type).
encode takes a row that check returned; decode takes bytes that encode produced for the same schema, and
is unspecified on any other bytes.
AnyRow.encode takes values that are None, an int in [-2**63, 2**63), a float, or a str under 2**16 UTF-8
bytes; any other type (bool, bytes, ...) raises KeyError, and a larger int or str raises struct.error.
AnyRow.decode takes bytes that AnyRow.encode produced, and is unspecified on any other bytes.
"""

import struct
from dataclasses import dataclass

TYPES = ("INTEGER", "REAL", "TEXT")
_INT, _REAL, _LEN = struct.Struct(">q"), struct.Struct(">d"), struct.Struct(">H")


@dataclass(frozen=True)
class Column:
    """A column of a schema: its name, its type, and whether it is NOT NULL."""
    name: str
    type: str                 # "INTEGER" | "REAL" | "TEXT"
    not_null: bool = False


class Schema:
    """The columns of a table (or of an index key), and how a row of them is encoded and decoded."""

    def __init__(self, columns: list[Column]):
        if not columns:
            raise ValueError("a schema has at least one column")
        for c in columns:
            if c.type not in TYPES:
                raise TypeError(f"unsupported type {c.type}; only {', '.join(TYPES)}")
        self.columns = list(columns)
        self.names = [c.name for c in columns]
        # with no TEXT column, a row without NULLs has a fixed layout and is unpacked at once
        self._fixed = None if any(c.type == "TEXT" for c in columns) else \
            struct.Struct(">" + "".join("q" if c.type == "INTEGER" else "d" for c in columns))

    def __len__(self) -> int:
        return len(self.columns)

    def index_of(self, name: str) -> int:
        lowered = [n.lower() for n in self.names]
        if name.lower() not in lowered:
            raise KeyError(f"no column {name}")
        return lowered.index(name.lower())

    def check(self, values: tuple) -> tuple:
        """Check and convert a row: the number of values, NOT NULL, the types (an INTEGER column takes 3.0
        but not 3.5), and the ranges: INTEGER in [-2**63, 2**63), TEXT under 2**16 UTF-8 bytes."""
        if len(values) != len(self.columns):
            raise ValueError(f"expected {len(self.columns)} values, got {len(values)}")
        out = []
        for c, v in zip(self.columns, values):
            if v is None:
                if c.not_null:
                    raise ValueError(f"NOT NULL constraint: column {c.name} cannot be NULL")
            elif c.type == "INTEGER":
                if isinstance(v, float) and v.is_integer():
                    v = int(v)
                if not isinstance(v, int) or isinstance(v, bool):
                    raise TypeError(f"column {c.name} is INTEGER and cannot hold {v!r}")
                if not -2**63 <= v < 2**63:
                    raise ValueError(f"column {c.name}: {v} is outside the range of INTEGER")
            elif c.type == "REAL":
                if not isinstance(v, (int, float)) or isinstance(v, bool):
                    raise TypeError(f"column {c.name} is REAL and cannot hold {v!r}")
                try:
                    v = float(v)
                except OverflowError:
                    raise ValueError(f"column {c.name}: {v} is outside the range of REAL") from None
            elif not isinstance(v, str):
                raise TypeError(f"column {c.name} is TEXT and cannot hold {v!r}")
            elif len(v.encode("utf-8")) >= 2**16:
                raise ValueError(f"column {c.name}: TEXT too long; its UTF-8 must be under 65,536 bytes")
            out.append(v)
        return tuple(out)

    def encode(self, values: tuple) -> bytes:
        """A row -> the bytes of its record: the NULL bitmap, then the values in column
        order."""
        nulls = bytearray((len(self.columns) + 7) // 8)
        body = bytearray()
        for j, (c, v) in enumerate(zip(self.columns, values)):
            if v is None:
                nulls[j // 8] |= 1 << (j % 8)
            elif c.type == "INTEGER":
                body += _INT.pack(v)
            elif c.type == "REAL":
                body += _REAL.pack(v)
            else:
                b = v.encode("utf-8")
                body += _LEN.pack(len(b)) + b
        return bytes(nulls) + bytes(body)

    def decode(self, data: bytes) -> tuple:
        """The bytes of a record -> the row; the inverse of encode."""
        k = (len(self.columns) + 7) // 8
        if self._fixed is not None and not any(data[:k]):
            return self._fixed.unpack_from(data, k)
        pos, out = k, []
        for j, c in enumerate(self.columns):
            if data[j >> 3] >> (j & 7) & 1:
                out.append(None)
            elif c.type == "TEXT":
                n = _LEN.unpack_from(data, pos)[0]
                out.append(data[pos + 2:pos + 2 + n].decode("utf-8"))
                pos += 2 + n
            else:
                out.append((_INT if c.type == "INTEGER" else _REAL).unpack_from(data, pos)[0])
                pos += 8
        return tuple(out)

    def to_list(self) -> list:
        return [[c.name, c.type, c.not_null] for c in self.columns]

    @classmethod
    def from_list(cls, data: list) -> "Schema":
        return cls([Column(n, t, nn) for n, t, nn in data])


class AnyRow:
    """Rows whose column types are not known in advance (e.g. the values of expressions when sorting):
    each value is preceded by a byte that names its type.

    SQLite's record format also gives each value its own type (the serial type), so a column can hold
    values of different types."""

    _TAGS = {type(None): 0, int: 1, float: 2, str: 3}

    def encode(self, values) -> bytes:
        """A row -> bytes: each value carries its type, so no Schema is needed."""
        out = bytearray()
        for v in values:
            tag = self._TAGS[type(v)]
            out.append(tag)
            if tag == 1:
                out += _INT.pack(v)
            elif tag == 2:
                out += _REAL.pack(v)
            elif tag == 3:
                b = v.encode("utf-8")
                out += _LEN.pack(len(b)) + b
        return bytes(out)

    def decode(self, data) -> tuple:
        """bytes -> the row; the inverse of encode."""
        out, pos = [], 0
        while pos < len(data):
            tag, pos = data[pos], pos + 1
            if tag == 0:
                out.append(None)
            elif tag == 1:
                out.append(_INT.unpack_from(data, pos)[0])
                pos += 8
            elif tag == 2:
                out.append(_REAL.unpack_from(data, pos)[0])
                pos += 8
            else:
                n = _LEN.unpack_from(data, pos)[0]
                out.append(data[pos + 2:pos + 2 + n].decode("utf-8"))
                pos += 2 + n
        return tuple(out)
