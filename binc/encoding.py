"""Reading and writing the basic types. Numbers are big-endian."""

from .errors import InvalidOperation

FIRST_ALIAS = 1 << 31  # All ids are below this


class Reader:
    """Reads the content of one operation. Everything that isn't there makes the operation invalid."""

    __slots__ = ("data", "position", "end")

    def __init__(self, data, position=0, end=None):
        self.data = data
        self.position = position
        self.end = len(data) if end is None else end

    def bytes(self, count):
        start = self.position
        end = start + count
        if end > self.end:
            raise InvalidOperation("the operation is too short")
        self.position = end
        return self.data[start:end]

    def byte(self):
        position = self.position
        if position >= self.end:
            raise InvalidOperation("the operation is too short")
        self.position = position + 1
        return self.data[position]

    def varint(self):
        position = self.position
        if position < self.end:
            first = self.data[position]
            if first < 205:
                self.position = position + 1
                return first
        first = self.byte()
        if first < 237:
            return ((first - 205) << 8) + self.byte() + 204
        if first < 253:
            return ((first - 237) << 16) + int.from_bytes(self.bytes(2), "big") + 8396
        return int.from_bytes(self.bytes(_SIZES[first]), "big")

    def id(self):
        value = self.varint()
        if value >= FIRST_ALIAS:
            raise InvalidOperation("the id is too large")
        return value

    def field(self):
        """The name of a node is 0, and an attribute is its id + 1"""
        value = self.varint()
        if value > FIRST_ALIAS:
            raise InvalidOperation("the id is too large")
        return value

    def string(self):
        data = self.bytes(self.varint())
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            raise InvalidOperation("a string is not valid UTF-8") from None

    def data_bytes(self):
        return self.bytes(self.varint())

    def flag(self):
        value = self.byte()
        if value > 1:
            raise InvalidOperation("neither 0 nor 1")
        return value == 1

    @property
    def rest(self):
        """How many bytes haven't been read"""
        return self.end - self.position


_SIZES = {253: 3, 254: 4, 255: 8}
_INVERTED = bytes(255 - i for i in range(256))


def varint(value):
    if value < 205:
        if value < 0:
            raise InvalidOperation("a negative number")
        return _BYTES[value]
    if value < 8396:
        return (205 * 256 + value - 204).to_bytes(2, "big")
    if value < 1056972:
        return (237 * 65536 + value - 8396).to_bytes(3, "big")
    if value < 1 << 24:
        return b"\xfd" + value.to_bytes(3, "big")
    if value < 1 << 32:
        return b"\xfe" + value.to_bytes(4, "big")
    if value < 1 << 64:
        return b"\xff" + value.to_bytes(8, "big")
    raise InvalidOperation("the number is too large")


_BYTES = [bytes([i]) for i in range(205)]


def string(text):
    return sized(text.encode("utf-8"))


def sized(data):
    """Bytes with their number in front"""
    return varint(len(data)) + data


def frame(number, content):
    """A whole operation: its id, inverted, the size and the content"""
    return varint(number).translate(_INVERTED) + varint(len(content)) + content


def read_frame(data, position):
    """The id of an operation, where its content starts, and where it ends. Raises `IndexError` if the data ends earlier."""
    first = data[position] ^ 0xFF
    position += 1
    if first >= 205:
        size = 1 if first < 237 else 2 if first < 253 else _SIZES[first]
        rest = data[position : position + size]
        if len(rest) < size:
            raise IndexError
        position += size
        # Not with the inverted bytes of the first one, which is already right
        first = Reader(bytes([first]) + rest.translate(_INVERTED)).varint()
    size = data[position]
    position += 1
    if size >= 205:
        count = 1 if size < 237 else 2 if size < 253 else _SIZES[size]
        rest = data[position : position + count]
        if len(rest) < count:
            raise IndexError
        position += count
        size = Reader(bytes([size]) + rest).varint()
    end = position + size
    if end > len(data):
        raise IndexError
    return first, position, end
