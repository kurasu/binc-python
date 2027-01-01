"""The values of attributes. Each type has the number of the operation that sets it."""

from datetime import date, timedelta
from uuid import UUID

from .arrays import Array
from .encoding import sized, string, varint
from .errors import InvalidOperation
from .numbers import F32, F64, FLOATS, I64, INTEGERS, U64, Float, Integer
from .texts import Text
from .times import Time

BOOL, STRING, UUID_NUMBER, BINARY = 8, 9, 66, 80


class Image:
    """An image as in a file. `format` is one of the numbers below, or one from a later version."""

    __slots__ = ("format", "data")
    PNG, JPEG, GIF, WEBP = range(1, 5)
    number = 81

    def __init__(self, format, data):
        self.format = format
        self.data = bytes(data)

    @classmethod
    def of(cls, data):
        """Find the format of an image that was read from a file"""
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return cls(cls.PNG, data)
        if data[:3] == b"\xff\xd8\xff":
            return cls(cls.JPEG, data)
        if data[:6] in (b"GIF87a", b"GIF89a"):
            return cls(cls.GIF, data)
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return cls(cls.WEBP, data)
        raise ValueError("not a PNG, JPEG, GIF or WebP image")

    @classmethod
    def read(cls, r):
        return cls(r.varint(), r.data_bytes())

    def encode(self):
        return varint(self.format) + sized(self.data)

    def __eq__(self, other):
        return (self.format, self.data) == (other.format, other.data) if isinstance(other, Image) else NotImplemented

    def __hash__(self):
        return hash((self.format, self.data))

    def __repr__(self):
        name = {1: "PNG", 2: "JPEG", 3: "GIF", 4: "WebP"}.get(self.format, f"format {self.format}")
        return f"<Image {name}, {len(self.data)} bytes>"


class Reference:
    """Means a node, in this document if `source` is 0, and otherwise in another one, see `Document.sources`.

    `name` is the one of the node when the reference was made. Show it if the node can't be found."""

    __slots__ = ("source", "node", "name")
    number = 86

    def __init__(self, node, source=0, name=""):
        self.source = source
        self.node = node
        self.name = name

    @classmethod
    def read(cls, r):
        source, node = r.id(), r.id()
        return cls(node, source, r.string())

    def encode(self):
        return varint(self.source) + varint(self.node) + string(self.name)

    def _key(self):
        return self.source, self.node, self.name

    def __eq__(self, other):
        return self._key() == other._key() if isinstance(other, Reference) else NotImplemented

    def __hash__(self):
        return hash(self._key())

    def __repr__(self):
        return f"Reference({self.node}, source={self.source}, name={self.name!r})"


READERS = {
    BOOL: lambda r: r.byte() != 0,
    STRING: lambda r: r.string(),
    UUID_NUMBER: lambda r: UUID(bytes=bytes(r.bytes(16))),
    BINARY: lambda r: bytes(r.data_bytes()),
    Image.number: Image.read,
    Array.number: Array.read,
    Time.number: Time.read,
    Reference.number: Reference.read,
    Text.number: Text.read,
} | {n.number: n.read for n in INTEGERS + FLOATS}


def encode_value(value):
    """The number of the type, and the bytes of a value that `convert` has returned or that was read"""
    kind = type(value)
    if kind is str:
        return STRING, string(value)
    if kind is bool:
        return BOOL, b"\1" if value else b"\0"
    if kind is bytes:
        return BINARY, sized(value)
    if kind is UUID:
        return UUID_NUMBER, value.bytes
    return value.number, value.encode()


def kind_of(value):
    """The name of the type, as all tools of binc show it"""
    if isinstance(value, (Integer, Float)):
        return value.kind
    names = {str: "string", bool: "bool", bytes: "binary", UUID: "uuid"}
    return names.get(type(value)) or type(value).__name__.lower()


def convert(value, old=None):
    """Something of Python as a value that can be stored.

    An `int` is stored with 64 bits and a sign, and a `float` with 64 bits, unless the attribute already has a number of another
    type into which it fits."""
    if isinstance(value, Text):
        # Without what was only in the operation that it was read from
        return Text(value.data, value.runs)
    if isinstance(value, (bool, str, Integer, Float, UUID, Image, Array, Time, Reference)):
        # Not subclasses of `str` and others, which may behave differently
        return str(value) if isinstance(value, str) else value
    if isinstance(value, int):
        for kind in (type(old), I64, U64):
            if issubclass(kind, Integer):
                low, high = kind.limits()
                if low <= value <= high:
                    return kind(value)
        raise InvalidOperation(f"{value} is too large for 64 bits")
    if isinstance(value, float):
        return F32(value) if type(old) is F32 else F64(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    if isinstance(value, (date, timedelta)):
        return Time.of(value)
    raise TypeError(f"an attribute can't have a value of the type {type(value).__name__}")


def is_same(a, b):
    """Whether two values are the same in a file. For Python, `True`, `1` and `1.0` are equal."""
    if type(a) is not type(b):
        return False
    return a.raw == b.raw if isinstance(a, Float) else a == b
