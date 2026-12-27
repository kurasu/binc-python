"""Numbers that know their type in the file.

They are ordinary numbers of Python: `U8(2) + 1` is 3. A plain `int` or `float` can be stored as well, see `Node`."""

import struct


class Integer(int):
    """The class of all integers with a type"""

    number = size = signed = kind = None

    def __new__(cls, value=0):
        self = int.__new__(cls, value)
        low, high = cls.limits()
        if not low <= self <= high:
            raise ValueError(f"{int(self)} is not from {low} to {high}")
        return self

    @classmethod
    def limits(cls):
        bits = 8 * cls.size
        return (-1 << bits - 1, (1 << bits - 1) - 1) if cls.signed else (0, (1 << bits) - 1)

    @classmethod
    def read(cls, r):
        return int.__new__(cls, int.from_bytes(r.bytes(cls.size), "big", signed=cls.signed))

    def encode(self):
        return int(self).to_bytes(self.size, "big", signed=self.signed)

    def __repr__(self):
        return f"{type(self).__name__}({int(self)})"

    __str__ = int.__repr__


class Float(float):
    """The class of all floats with a type. They keep their bytes, because there are many different NaNs."""

    __slots__ = ("raw",)
    number = size = kind = _format = None

    def __new__(cls, value=0.0):
        try:
            return cls._of(struct.pack(cls._format, value))
        except OverflowError:
            raise ValueError(f"{value} is too large") from None

    @classmethod
    def _of(cls, raw):
        self = float.__new__(cls, struct.unpack(cls._format, raw)[0])
        self.raw = raw
        return self

    @classmethod
    def read(cls, r):
        return cls._of(bytes(r.bytes(cls.size)))

    def encode(self):
        return self.raw

    def __reduce__(self):
        return self._of, (self.raw,)

    def __repr__(self):
        return f"{type(self).__name__}({float(self)!r})"

    __str__ = float.__repr__


def _define(name, number, size, signed):
    kind = name.lower()
    text = f"{'A signed' if signed else 'An unsigned'} integer with {8 * size} bits"
    members = {"__slots__": (), "__doc__": text, "__module__": __name__}
    return type(name, (Integer,), members | {"number": number, "size": size, "signed": signed, "kind": kind})


U8 = _define("U8", 67, 1, False)
U16 = _define("U16", 68, 2, False)
U24 = _define("U24", 69, 3, False)
U32 = _define("U32", 70, 4, False)
U64 = _define("U64", 71, 8, False)
I8 = _define("I8", 72, 1, True)
I16 = _define("I16", 73, 2, True)
I24 = _define("I24", 74, 3, True)
I32 = _define("I32", 75, 4, True)
I64 = _define("I64", 76, 8, True)


class F32(Float):
    """A float with 32 bits"""

    __slots__ = ()
    number, size, kind, _format = 78, 4, "f32", ">f"


class F64(Float):
    """A float with 64 bits"""

    __slots__ = ()
    number, size, kind, _format = 79, 8, "f64", ">d"


INTEGERS = (U8, U16, U24, U32, U64, I8, I16, I24, I32, I64)
FLOATS = (F32, F64)
