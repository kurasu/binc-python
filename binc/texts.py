"""Characters with formats, such as the text of a paragraph (binc v1.2)"""

from .encoding import Reader, varint
from .errors import InvalidOperation


_REFERENCE = 86


def check_range(data, start, length):
    """Both ends have to be between two characters. Positions are bytes of UTF-8."""
    if start < 0 or length < 0 or start + length > len(data):
        raise InvalidOperation("the position is outside of the text")
    for position in (start, start + length):
        if position < len(data) and data[position] & 0xC0 == 0x80:
            raise InvalidOperation("the position is inside of a character")


def byte_range(text, start, length):
    """Positions in characters of Python as positions in bytes"""
    if start < 0 or length < 0 or start + length > len(text):
        raise InvalidOperation("the position is outside of the text")
    return len(text[:start].encode("utf-8")), len(text[start : start + length].encode("utf-8"))


def _merge(runs):
    """Without empty ranges, and neighbours with the same formats are one"""
    result = []
    for length, formats in runs:
        if not length:
            continue
        if result and result[-1][1] == formats:
            result[-1] = (result[-1][0] + length, formats)
        else:
            result.append((length, formats))
    return tuple(result)


class Text:
    """Characters, of which each has formats: attributes with a value, such as `strong` = true.

    A text never changes. Use `Node.splice_text`, `Node.format_text` and `Node.move_text` to edit the one of a node."""

    __slots__ = ("data", "runs", "sources", "last_format")
    number = 87

    def __init__(self, text="", runs=None):
        """`runs` are ranges with their length in bytes, and their formats, which are the encoded values sorted by attribute"""
        self.data = text.encode("utf-8") if isinstance(text, str) else text
        self.runs = _merge([(len(self.data), ())] if runs is None else runs)
        # The sources of all references among the formats as they were read, and the highest id of a format, also of those that don't
        # count, because they are for an empty range, or replaced in the same one
        self.sources = frozenset()
        self.last_format = -1

    @property
    def string(self):
        """Only the characters"""
        return self.data.decode("utf-8")

    def spans(self):
        """The characters in ranges with the same formats: a string, and a dictionary with the id and the value of each format.
        `Node.spans` has names instead of ids."""
        start = 0
        for length, formats in self.runs:
            yield self.data[start : start + length].decode("utf-8"), decode_formats(formats)
            start += length

    def formats_used(self):
        return {f for _, formats in self.runs for f in formats}

    def _cut(self, start, end):
        """The ranges of a part"""
        result, position = [], 0
        for length, formats in self.runs:
            a, b = max(position, start), min(position + length, end)
            if a < b:
                result.append((b - a, formats))
            position += length
            if position >= end:
                break
        return result

    def part(self, start, length):
        check_range(self.data, start, length)
        return Text(self.data[start : start + length], self._cut(start, start + length))

    def replaced(self, start, length, other):
        """With another text in place of a range"""
        check_range(self.data, start, length)
        end = start + length
        runs = self._cut(0, start) + list(other.runs) + self._cut(end, len(self.data))
        return Text(b"".join((self.data[:start], other.data, self.data[end:])), runs)

    def spliced(self, start, remove, insert, inherit):
        """`inherit` tells where the formats of the new characters are from: 0 nowhere, 1 the one before, 2 the one after"""
        check_range(self.data, start, remove)
        neighbour = start - 1 if inherit == 1 else start
        run = self._cut(neighbour, neighbour + 1) if inherit and neighbour >= 0 else ()
        return self.replaced(start, remove, Text(insert, [(len(insert), run[0][1] if run else ())]))

    def formatted(self, start, length, attribute, value):
        """With one format changed. The value is encoded, or `None` to remove the format."""
        check_range(self.data, start, length)

        def change(formats):
            others = [f for f in formats if f[0] != attribute]
            return tuple(sorted(others + [(attribute, *value)] if value else others))

        end = start + length
        middle = [(size, change(formats)) for size, formats in self._cut(start, end)]
        return Text(self.data, self._cut(0, start) + middle + self._cut(end, len(self.data)))

    @classmethod
    def read(cls, r):
        data = r.string().encode("utf-8")
        runs, start, sources, last = [], 0, set(), -1
        for _ in range(r.varint()):
            length = r.varint()
            check_range(data, start, length)
            formats = {}
            for _ in range(r.varint()):
                attribute = r.id()
                number, value = read_format(r.varint(), r)
                formats[attribute] = (attribute, number, value)
                last = max(last, attribute)
                if number == _REFERENCE:
                    sources.add(Reader(value).id())
            runs.append((length, tuple(sorted(formats.values()))))
            start += length
        runs.append((len(data) - start, ()))
        self = cls(data, runs)
        self.sources = frozenset(sources)
        self.last_format = last
        return self

    def encode(self):
        runs = list(self.runs)
        if runs and not runs[-1][1]:
            runs.pop()
        out = [varint(len(self.data)), self.data, varint(len(runs))]
        for length, formats in runs:
            out += varint(length), varint(len(formats))
            for attribute, number, value in formats:
                out += varint(attribute), varint(number), value
        return b"".join(out)

    def __len__(self):
        """The number of characters"""
        return len(self.string)

    def __bool__(self):
        return bool(self.data)

    def __eq__(self, other):
        return (self.data, self.runs) == (other.data, other.runs) if isinstance(other, Text) else NotImplemented

    def __hash__(self):
        return hash((self.data, self.runs))

    def __str__(self):
        return self.string

    def __repr__(self):
        return f"<Text {self.string!r}>"


def read_format(number, r):
    """The number of the type, and the value as it is written"""
    from .values import READERS, encode_value

    if number in (80, 81, 82, 87) or number not in READERS:
        raise InvalidOperation("a format can't have a value of this type")
    return encode_value(READERS[number](r))


def encode_format(value):
    from .values import encode_value

    number, data = encode_value(value)
    if number in (80, 81, 82, 87):
        raise InvalidOperation("a format can't have a value of this type")
    return number, data


def decode_formats(formats):
    from .values import READERS

    return {attribute: READERS[number](Reader(value)) for attribute, number, value in formats}


def encode_runs_as_edits(text):
    """The formats of a text as edits: start, length, attribute, and the encoded value"""
    start = 0
    for length, formats in text.runs:
        for attribute, *value in formats:
            yield start, length, attribute, tuple(value)
        start += length


def format_bytes(value):
    return varint(0) if value is None else varint(value[0]) + value[1]

