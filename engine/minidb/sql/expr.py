"""Expressions: a bound expression is compiled into a Python function from a row to a value.

Values are SQLite's: NULL is None, an INTEGER an int in [-2**63, 2**63), a REAL a float that is not NaN, a
TEXT a str. Truth values are 1 (TRUE), 0 (FALSE) and None (UNKNOWN), as in Chapter 2's three-valued logic:
a comparison with NULL on either side is UNKNOWN, and WHERE keeps only the rows whose condition is TRUE.

The rules for values follow SQLite 3.45.1, the version of the build and of Colab, so that the engine's
results can be compared with SQLite's, value and type (differential testing, Chapter 6):
  * Arithmetic on two INTEGERs gives an INTEGER; when the exact result lies outside 64 bits, the operation is
    done on REALs instead (9223372036854775807 + 1 is 9.223372036854776e+18). Division and remainder by zero
    give NULL, and so does a result that is not a number (1e308 * 10 - 1e308 * 10). % works on its operands
    as integers, and its result is a REAL when either operand is not an INTEGER.
  * TEXT in arithmetic counts as the longest prefix that reads as a number: '12abc' + 1 is 13, 'abc' + 1 is
    1, '1.5x' + 1 is 2.5; an integer prefix outside 64 bits reads as a REAL. A TEXT taken as an integer (CAST
    to INTEGER, the operands of %, the positions of SUBSTR) counts as its longest integer prefix: '1e3' is 1.
    An integer prefix longer than 4,300 digits, Python's limit for int, is outside the inputs (ValueError).
  * A REAL becomes TEXT (CAST, ||, LENGTH, LIKE) with 15 significant digits, ties away from zero, and at
    least one digit after the point: '1.0e+20', and '0.3' for 0.1 + 0.2.
  * ABS of the smallest INTEGER, and a SUM of INTEGERs whose total lies outside 64 bits, raise DataError
    ("integer overflow").
  * COALESCE, IFNULL, CASE and IN evaluate their operands in order and stop when the result is known; IN
    evaluates its left operand first, then the items of its list up to the first equal to it.

Where the engine differs from SQLite 3.45.1:
  * Comparisons follow rules (1)-(3) of Chapter 2's "How SQLite compares values", but not rule (4): the
    engine never converts by affinity. SQLite converts the other side when one side is a column (or a CAST)
    of another type; so for a TEXT column k holding '1', k = 1 is true in SQLite and false in the engine,
    where every number is less than every TEXT. Two constants compare alike in both.
  * SUM raises "integer overflow" only when the total of its INTEGERs lies outside 64 bits; SQLite raises
    also when a partial sum does, in the order it reads the rows. So the engine's SUM of INTEGERs does not
    depend on the order of the rows, which merging partial states needs (Aggregate.merge).
  * SUM and AVG keep the INTEGERs' sum exactly and add the REALs in the order the rows arrive; with a REAL
    among the values, the result is the REAL nearest to the sum of the two parts, and an INTEGER sum outside
    64 bits raises nothing. SQLite 3.45.1 corrects the rounding errors as it adds (Kahan-Babuska-Neumaier
    summation), so the results may differ in the last digits, as ten times 0.1 sums to 0.9999999999999999 in
    the engine and to 1.0 in SQLite 3.45.1, or after cancellation in all of them, as 1e16, 1.0 and -1e16 sum
    to 0.0 in the engine and to 1.0 in SQLite. A sum of REALs depends on the order of the rows too, and on how
    Aggregate.merge splits them: 1e16 and -1e16 summed apart from 1.0 give 1.0.
  * REAL literals, and TEXT read as a REAL, are correctly rounded (Python's float). SQLite's reading is not
    always: 8.3e+26 becomes 8.300000000000001e+26. Its 15 digits of a REAL's text are computed approximately
    too, and for a few values in 100,000 the 15th digit differs.
  * SQLite evaluates every item of an IN list of three or more constants, and never the left operand of
    IN (): 1 IN (1, ABS(-9223372036854775808), 2) raises "integer overflow" there and gives 1 in the engine,
    and ABS(-9223372036854775808) IN () gives 0 there and raises in the engine.
  * SQLite skips the other operand of AND when one side is the integer literal 0, so an operand that would
    raise DataError does not raise there; the engine evaluates both sides.
  * The engine's functions treat the character U+0000 as any other; SQLite's LENGTH, LIKE and SUBSTR stop
    at it.
SQLite's versions differ too: ROUND follows the rule of 3.45.1, which rounds the binary value (3.45.1 computes
it approximately, and for a few values in 100,000 its last bit differs); older versions such as 3.37.2 round a
decimal approximation (Ubuntu 22.04 has 3.37.2), so ROUND(1.005, 2) is 1.01 there and 1.0 in 3.45.1 and in
the engine. 3.37.2 also sums REAL values without correction, as the engine does, but sums the INTEGERs as
REALs too when a REAL is among them or for AVG, raises "integer overflow" when the INTEGERs before a REAL
overflow, and writes the 15th digit of a REAL less accurately.
"""

import math
import re
import string
from decimal import ROUND_HALF_UP, Context, Decimal
from fractions import Fraction
from functools import lru_cache, total_ordering

from ..errors import BindError, DataError, NotSupported
from .ast import BinOp, Case, ColRef, Func, Lit, Param, Unary, is_aggregate, sql

INT_MIN, INT_MAX = -2**63, 2**63 - 1

_SPACE = "[ \t\n\v\f\r]*"                             # the spaces SQLite skips: ASCII only
_NUMBER_PREFIX = re.compile(_SPACE + r"[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?")
_INTEGER_PREFIX = re.compile(_SPACE + r"[+-]?[0-9]+")
_INTEGER_TEXT = re.compile(_SPACE + r"[+-]?[0-9]+" + _SPACE)


# ---------------------------------------------------------------- values
def _num(v):
    """A value as a number: a number as it is, a TEXT by its longest numeric prefix (0 if none). The prefix is
    an INTEGER when it has no point and no exponent and fits in 64 bits, a REAL otherwise."""
    if not isinstance(v, str):
        return v
    m = _NUMBER_PREFIX.match(v)
    if not m:
        return 0
    text = m.group(0)
    if any(c in text for c in ".eE"):
        return float(text)
    n = int(text)
    return n if INT_MIN <= n <= INT_MAX else float(text)


def _int64(v):
    """A value as an INTEGER, as SQLite converts it: a REAL is truncated toward zero, a TEXT is read by its
    longest integer prefix ('12.9' is 12, '1e3' is 1), and both are clamped to 64 bits."""
    if v is None:
        return None
    if isinstance(v, float):
        if v >= 2.0**63:
            return INT_MAX
        if v < -(2.0**63):
            return INT_MIN
        return int(v)
    if isinstance(v, str):
        m = _INTEGER_PREFIX.match(v)
        v = int(m.group(0)) if m else 0
    return min(max(v, INT_MIN), INT_MAX)


def _int32(v) -> int:
    """A value as SQLite's C int (sqlite3_value_int): the INTEGER of _int64, kept to its low 32 bits."""
    return (_int64(v) + 2**31) % 2**32 - 2**31


_DIGITS = Context(prec=1200)                          # enough for the exact decimal value of any float


def real_text(r: float) -> str:
    """A REAL as text, as SQLite writes it ("%!.15g"): 15 significant digits, ties away from zero; the exponent
    form below 1e-4 and from 1e15; at least one digit after the point. It assumes the decimal module's default
    context (28 digits), which the engine never changes."""
    if math.isinf(r):
        return "Inf" if r > 0 else "-Inf"
    if r == 0:
        return "0.0"
    sign = "-" if r < 0 else ""
    d = abs(Decimal(r))                               # its value, rounded by abs to the context's 28 digits
    exp = d.adjusted()                                # d = m.mmm... times 10**exp
    m = int(d.scaleb(14 - exp, _DIGITS).quantize(Decimal(1), ROUND_HALF_UP, _DIGITS))
    if m == 10**15:                                   # 9.999...95 rounded up to 10.0
        m, exp = 10**14, exp + 1
    digits = str(m).rstrip("0")
    if -4 <= exp < 15:
        if exp >= 0:
            whole, frac = digits[:exp + 1].ljust(exp + 1, "0"), digits[exp + 1:]
        else:
            whole, frac = "0", "0" * (-exp - 1) + digits
        return f"{sign}{whole}.{frac or '0'}"
    return f"{sign}{digits[0]}.{digits[1:] or '0'}e{'-' if exp < 0 else '+'}{abs(exp):02d}"


def to_text(v):
    """A value as TEXT; NULL stays NULL."""
    if v is None or isinstance(v, str):
        return v
    return real_text(v) if isinstance(v, float) else str(v)


def truth(v):
    """A value as a truth value: 1 (TRUE), 0 (FALSE) or None (UNKNOWN). A number is TRUE when it is not 0; a
    TEXT counts as its numeric prefix."""
    if v is None:
        return None
    return 1 if _num(v) != 0 else 0


def sort_key(v):
    """The order of values across types: NULL < numbers < TEXT (SQLite's)."""
    if v is None:
        return (0, 0)
    return (2, v) if isinstance(v, str) else (1, v)


@total_ordering
class Desc:
    """A sort key in reverse (ORDER BY ... DESC): a string cannot be negated, so it is wrapped and the sides of
    each comparison are swapped."""
    __slots__ = ("k",)

    def __init__(self, k):
        self.k = k

    def __eq__(self, other):
        return self.k == other.k

    def __lt__(self, other):
        return other.k < self.k


def compare(a, b):
    """-1, 0 or 1 as a is less than, equal to, or greater than b; None when either is NULL."""
    if a is None or b is None:
        return None
    ka, kb = sort_key(a), sort_key(b)
    return (ka > kb) - (ka < kb)


def like(value, pattern):
    """value LIKE pattern: % matches any string, _ any one character. Only the ASCII letters have case, so
    'a' LIKE 'A' is TRUE but 'é' LIKE 'É' is not (SQLite's default)."""
    if value is None or pattern is None:
        return None
    return 1 if _like_rx(to_text(pattern)).fullmatch(to_text(value)) else 0


@lru_cache(maxsize=256)
def _like_rx(pattern: str):
    rx = "".join(".*" if c == "%" else "." if c == "_" else re.escape(c) for c in pattern)
    return re.compile(rx, re.IGNORECASE | re.ASCII | re.DOTALL)     # ASCII: only a-z and A-Z have case


def _arith(op, a, b):
    """a op b for op in + - * / %, as SQLite computes it."""
    if a is None or b is None:
        return None
    x, y = _num(a), _num(b)
    if isinstance(x, int) and isinstance(y, int):
        if op in ("/", "%") and y == 0:
            return None
        if op == "+":
            r = x + y
        elif op == "-":
            r = x - y
        elif op == "*":
            r = x * y
        else:                                        # / and % truncate toward zero, as C does
            q, m = abs(x) // abs(y), abs(x) % abs(y)
            r = (q if (x >= 0) == (y >= 0) else -q) if op == "/" else (m if x >= 0 else -m)
        if INT_MIN <= r <= INT_MAX:
            return r
    if op == "%":                                    # the operands as integers, the result a REAL
        x, y = _int64(a), _int64(b)
        if y == 0:
            return None
        m = abs(x) % abs(y)
        return float(m if x >= 0 else -m)
    x, y = float(x), float(y)
    if op == "/" and y == 0:
        return None
    r = x + y if op == "+" else x - y if op == "-" else x * y if op == "*" else x / y
    return None if math.isnan(r) else r


def _negate(v):
    """-v, which SQLite computes as 0 - v."""
    return _arith("-", 0, v)


def _and(a, b):
    a, b = truth(a), truth(b)
    if a == 0 or b == 0:
        return 0
    return None if a is None or b is None else 1


def _or(a, b):
    a, b = truth(a), truth(b)
    if a == 1 or b == 1:
        return 1
    return None if a is None or b is None else 0


def _not(a):
    a = truth(a)
    return None if a is None else 1 - a


def _in(v, items):
    """v IN (items), where items yields the values of the list one at a time; the rest is not evaluated once
    one equals v. An empty list gives FALSE, even for a NULL v."""
    unknown = False
    for x in items:
        if v is None:
            return None
        k = compare(v, x)
        if k == 0:
            return 1
        unknown = unknown or k is None
    return None if unknown else 0


# ---------------------------------------------------------------- scalar functions
def _abs(x):
    """ABS: an INTEGER stays an INTEGER, anything else becomes a REAL ('-5' gives 5.0)."""
    if x is None:
        return None
    if isinstance(x, int):
        if x == INT_MIN:
            raise DataError("integer overflow")
        return abs(x)
    return abs(float(_num(x)))


def _round(x, digits=0):
    """ROUND by the rule of SQLite 3.45.1 (its last bit may differ, and older versions differ more; see the top
    of this file): digits
    is kept in 0..30. With 0 digits, x + 0.5 (x - 0.5 below 0) is truncated toward zero; otherwise the binary
    value of x, not the decimal that repr prints, is rounded to digits places, ties away from zero."""
    if x is None or digits is None:
        return None
    x, n = float(_num(x)), min(max(_int32(digits), 0), 30)
    if abs(x) > 2.0**52:                             # REALs this large are integers: nothing to round
        return x
    if n == 0:
        return float(int(x + 0.5 if x >= 0 else x - 0.5))
    q = Decimal(1).scaleb(-n)
    return float(Decimal(x).quantize(q, ROUND_HALF_UP, Context(prec=60)))    # Decimal(x) is the exact value


def _substr(s, start, *length):
    """SUBSTR(s, start[, length]): characters numbered from 1, and 0 is the place before the first, so
    SUBSTR('abc', 0, 2) is 'a'; a negative start counts from the end, -1 being the last character; a negative
    length takes the characters before start. start and length are
    SQLite's C ints (_int32)."""
    if s is None or start is None or (length and length[0] is None):
        return None
    s = to_text(s)
    p1, p2 = _int32(start), _int32(length[0]) if length else 1_000_000_000    # SQLite's longest TEXT
    neg = p2 < 0
    if neg:
        p2 = -p2
    if p1 < 0:
        p1 += len(s)
        if p1 < 0:
            p2, p1 = max(p2 + p1, 0), 0
    elif p1 > 0:
        p1 -= 1
    elif p2 > 0:
        p2 -= 1
    if neg:
        p1 -= p2
        if p1 < 0:
            p2, p1 = p2 + p1, 0
    return s[p1:p1 + p2]


def _cast(v, target):
    if v is None:
        return None
    if target == "TEXT":
        return to_text(v)
    if target == "INTEGER":
        return _int64(v)
    return float(_num(v))


def _nullif(a, b):
    return None if compare(a, b) == 0 else a


def _scalar_min(*args):
    """MIN(a, b, ...): NULL if any argument is; among equal values (2 and 2.0, 0.0 and -0.0) the last."""
    if None in args:
        return None
    best = args[0]
    for x in args[1:]:
        if compare(best, x) >= 0:
            best = x
    return best


def _scalar_max(*args):
    """MAX(a, b, ...): NULL if any argument is; among equal values the first."""
    if None in args:
        return None
    best = args[0]
    for x in args[1:]:
        if compare(best, x) < 0:
            best = x
    return best


ASCII_UPPER = str.maketrans(string.ascii_lowercase, string.ascii_uppercase)   # SQLite's UPPER and LOWER
ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)   # change ASCII letters only

FUNCTIONS = {   # name: (function, fewest arguments, most arguments); each handles NULL itself
    "ABS": (_abs, 1, 1),
    "LENGTH": (lambda x: None if x is None else len(to_text(x)), 1, 1),
    "LOWER": (lambda x: None if x is None else to_text(x).translate(ASCII_LOWER), 1, 1),
    "UPPER": (lambda x: None if x is None else to_text(x).translate(ASCII_UPPER), 1, 1),
    "SUBSTR": (_substr, 2, 3),
    "COALESCE": (None, 2, 99),                       # compiled apart: the first argument that is not NULL
    "IFNULL": (None, 2, 2),
    "NULLIF": (_nullif, 2, 2),
    "ROUND": (_round, 1, 2),
    "MIN": (_scalar_min, 2, 99),                     # two or more arguments: a scalar function; one: an aggregate
    "MAX": (_scalar_max, 2, 99),
}


def check_function(e: Func) -> None:
    if is_aggregate(e):
        if len(e.args) != 1:
            raise BindError(f"{e.name} takes exactly one argument")
        return
    if e.name == "CAST":
        return
    if e.name not in FUNCTIONS:
        raise NotSupported(f"the function {e.name} is not supported")
    _, lo, hi = FUNCTIONS[e.name]
    if not lo <= len(e.args) <= hi:
        raise BindError(f"wrong number of arguments to {e.name}")


# ---------------------------------------------------------------- compiling
def compile_expr(e, resolve, params=()):
    """An expression -> a function from a row to a value.

    resolve(node) gives the position of node in the input row, or None if it is not there: before
    aggregation only ColRefs are in the row; after it, each grouping expression and each aggregate call also
    has a position."""
    pos = resolve(e)
    if pos is not None:
        return lambda row: row[pos]
    if isinstance(e, ColRef):
        raise BindError(f"the column {e.label} is not in this step's input")
    if is_aggregate(e):
        raise BindError(f"the aggregate {sql(e)} cannot be used here (in WHERE, for instance; use HAVING)")
    if isinstance(e, Lit):
        v = e.value
        return lambda row: v
    if isinstance(e, Param):
        if e.index >= len(params):
            raise BindError(f"too few parameters: the {e.index + 1}th ? has no value")
        v = params[e.index]
        return lambda row: v

    def c(x):
        return compile_expr(x, resolve, params)

    if isinstance(e, Unary):
        f = c(e.operand)
        if e.op == "IS NULL":
            return lambda row: 1 if f(row) is None else 0
        if e.op == "IS NOT NULL":
            return lambda row: 0 if f(row) is None else 1
        if e.op == "NOT":
            return lambda row: _not(f(row))
        if e.op == "-":
            return lambda row: _negate(f(row))
        return f                                     # unary plus changes nothing
    if isinstance(e, BinOp):
        op = e.op
        if op.endswith("BETWEEN"):
            x, lo, hi = c(e.left), c(e.right[0]), c(e.right[1])
            neg = op.startswith("NOT")

            def between(row):
                v = x(row)
                cl, ch = compare(v, lo(row)), compare(v, hi(row))
                r = _and(None if cl is None else int(cl >= 0), None if ch is None else int(ch <= 0))
                return _not(r) if neg else r
            return between
        if op.endswith("IN"):
            x, items = c(e.left), [c(v) for v in e.right]
            if op.startswith("NOT"):
                return lambda row: _not(_in(x(row), (f(row) for f in items)))
            return lambda row: _in(x(row), (f(row) for f in items))
        a, b = c(e.left), c(e.right)
        if op == "AND":
            return lambda row: _and(a(row), b(row))
        if op == "OR":
            return lambda row: _or(a(row), b(row))
        if op in ("+", "-", "*", "/", "%"):
            return lambda row: _arith(op, a(row), b(row))
        if op == "||":
            def concat(row):
                x, y = a(row), b(row)
                return None if x is None or y is None else to_text(x) + to_text(y)
            return concat
        if op.endswith("LIKE"):
            if op.startswith("NOT"):
                return lambda row: _not(like(a(row), b(row)))
            return lambda row: like(a(row), b(row))
        if op in ("IS", "IS NOT"):                   # NULL compared as a value: never UNKNOWN
            def is_same(row):
                x, y = a(row), b(row)
                same = (x is None and y is None) or (x is not None and y is not None and compare(x, y) == 0)
                return int(same == (op == "IS"))
            return is_same
        tests = {"=": lambda k: k == 0, "<>": lambda k: k != 0, "<": lambda k: k < 0,
                 "<=": lambda k: k <= 0, ">": lambda k: k > 0, ">=": lambda k: k >= 0}
        if op in tests:
            t = tests[op]
            return lambda row: None if (k := compare(a(row), b(row))) is None else int(t(k))
        raise NotSupported(f"the operator {op} is not supported")
    if isinstance(e, Case):
        whens = [(c(w), c(v)) for w, v in e.whens]
        default = c(e.default) if e.default is not None else (lambda row: None)

        def case(row):
            for w, v in whens:
                if truth(w(row)) == 1:
                    return v(row)
            return default(row)
        return case
    if isinstance(e, Func):
        if e.name == "CAST":
            f, target = c(e.args[0]), e.args[1].value
            return lambda row: _cast(f(row), target)
        args = [c(a) for a in e.args]
        if e.name in ("COALESCE", "IFNULL"):
            def coalesce(row):
                for g in args:
                    if (v := g(row)) is not None:
                        return v
                return None
            return coalesce
        fn = FUNCTIONS[e.name][0]
        return lambda row: fn(*[g(row) for g in args])
    raise NotSupported(f"unsupported expression {e!r}")


# ---------------------------------------------------------------- aggregates
def _summand(v):
    """The value SUM and AVG add for v, as SQLite: a number as it is; a TEXT that is an integer within 64 bits,
    with nothing but spaces around it, that INTEGER; any other TEXT the REAL of its numeric prefix ('5abc'
    adds 5.0, 'abc' adds 0.0)."""
    if not isinstance(v, str):
        return v
    if _INTEGER_TEXT.fullmatch(v) and INT_MIN <= (n := int(v)) <= INT_MAX:
        return n
    return float(_num(v))


class Aggregate:
    """The state of one aggregate (COUNT, SUM, AVG, MIN or MAX, maybe with DISTINCT) over a group.

    An aggregate is computed in four steps: an initial state (the constructor), a step for each input value
    (add), a merge of two states (merge), and the final value (result). SUM and AVG keep the sum of the
    INTEGERs exactly and the sum of the REALs in floating point; so the state of a bag of values does not
    depend on the order in which they were added or merged, except for the rounding in the sum of the REALs,
    whose additions are not associative, and, for MIN, MAX and DISTINCT, which of two equal values of different
    types or signs (2 and 2.0, 0.0 and -0.0) is kept. A group may therefore be split into parts, each part aggregated
    apart, and the states merged in any order (Chapter 8's parallel aggregation)."""

    def __init__(self, name: str, star: bool = False, distinct: bool = False):
        self.name, self.star, self.distinct = name, star, distinct
        self.n = 0                                   # the values counted; for COUNT(*) the rows
        self.isum = 0                                # SUM, AVG: the sum of the INTEGERs, exact
        self.rsum = 0.0                              # SUM, AVG: the sum of the REALs, in floating point
        self.real = False                            # SUM, AVG: has a REAL been added?
        self.best = None                             # MIN, MAX: the smallest or largest so far
        self.seen = set()                            # DISTINCT: the values met so far

    def add(self, v) -> None:
        if self.star:                                # COUNT(*): rows with NULLs count too
            self.n += 1
            return
        if v is None:                                # the other aggregates skip NULL
            return
        if self.distinct:
            if v in self.seen:
                return
            self.seen.add(v)
        self._take(v)

    def _take(self, v) -> None:
        self.n += 1
        if self.name in ("SUM", "AVG"):
            x = _summand(v)
            if isinstance(x, int):
                self.isum += x
            else:
                self.rsum, self.real = self.rsum + x, True
        elif self.name in ("MIN", "MAX"):
            k = compare(v, self.best) if self.best is not None else None
            if self.best is None or (k < 0 if self.name == "MIN" else k > 0):
                self.best = v

    def merge(self, other: "Aggregate") -> "Aggregate":
        """Merge other's state into this one, giving the state of both inputs together; returns self."""
        if self.distinct:                            # a value both parts met counts once
            for v in other.seen:
                if v not in self.seen:
                    self.seen.add(v)
                    self._take(v)
            return self
        self.n += other.n
        self.isum, self.rsum, self.real = self.isum + other.isum, self.rsum + other.rsum, self.real or other.real
        if other.best is not None:
            k = compare(other.best, self.best) if self.best is not None else None
            if self.best is None or (k < 0 if self.name == "MIN" else k > 0):
                self.best = other.best
        return self

    def total(self):
        """The sum: the INTEGER sum while no REAL was added; otherwise the REAL nearest to the exact sum of the
        two parts (or Inf, or NULL for Inf - Inf)."""
        if not self.real:
            return self.isum
        if math.isinf(self.rsum) or math.isnan(self.rsum):
            return None if math.isnan(self.rsum) else self.rsum
        try:
            return float(self.isum + Fraction(self.rsum))
        except OverflowError:                        # beyond the largest REAL
            return math.copysign(math.inf, self.rsum)

    def result(self):
        if self.name == "COUNT":
            return self.n
        if self.n == 0:
            return None                              # no value that is not NULL: SUM, AVG, MIN, MAX are NULL
        if self.name == "SUM":
            total = self.total()
            if isinstance(total, int) and not INT_MIN <= total <= INT_MAX:
                raise DataError("integer overflow")
            return total
        if self.name == "AVG":
            total = self.total()
            return None if total is None else float(total) / self.n   # as SQLite: the sum as a REAL, divided
        return self.best
