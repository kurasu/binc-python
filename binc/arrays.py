"""Arrays with up to eight dimensions, which can be larger than the memory if most of the elements are zero"""

import itertools
import math
import struct

from .encoding import varint
from .errors import InvalidOperation, TooLarge
from .numbers import FLOATS, INTEGERS
from .packing import BLOCK, pack, unpack

_CHUNK = 1 << 16  # Bytes
_ZEROS = bytes(_CHUNK)
_LARGEST = (1 << 63) - 1
_MOST_PARTS = 1 << 24

# The number in files, the size in bytes, and the code in the module `struct`
_KINDS = {"bool": (8, 1, "B"), "f16": (77, 2, "e")}
_KINDS |= {n.kind: (n.number, n.size, c) for n, c in zip(INTEGERS + FLOATS, "BHTIQbhtiqfd")}
_NAMES = {number: kind for kind, (number, _, _) in _KINDS.items()}


def _is_zero(data):
    return data == _ZEROS[: len(data)]


class _Bytes:
    """Bytes in chunks, of which those that are missing are zero. Copies share chunks that nobody has changed."""

    def __init__(self, chunks=()):
        self.chunks = dict(chunks)
        self.changed = set()

    def chunk(self, index):
        """A chunk that can be changed. The last one can be longer than it should be until `freeze`."""
        if index not in self.changed:
            self.changed.add(index)
            self.chunks[index] = bytearray(self.chunks.get(index, b"").ljust(_CHUNK, b"\0"))
        return self.chunks[index]

    def freeze(self, length):
        for index in self.changed:
            chunk = bytes(self.chunks[index][: length - index * _CHUNK])
            if _is_zero(chunk):
                del self.chunks[index]
            else:
                self.chunks[index] = chunk
        return self.chunks

    def copy_run(self, to, source, start, length):
        """Copy bytes that are next to each other"""
        if length > 4 * _CHUNK:
            # Only look at the chunks that exist, since there can be a lot more
            for index in _existing(self.chunks, to, length):
                position = max(to, index * _CHUNK)
                size = min(to + length, (index + 1) * _CHUNK) - position
                if size == _CHUNK:
                    del self.chunks[index]
                    self.changed.discard(index)
                else:
                    self.chunk(index)[position % _CHUNK : position % _CHUNK + size] = bytes(size)
            if (to - start) % _CHUNK == 0:
                for index in _existing(source, start, length):
                    position = max(start, index * _CHUNK)
                    size = min(start + length, (index + 1) * _CHUNK) - position
                    target = to + position - start
                    if size == _CHUNK:
                        self.chunks[target // _CHUNK] = source[index].ljust(_CHUNK, b"\0")
                        self.changed.discard(target // _CHUNK)
                    else:
                        self._copy_pieces(target, source, position, size)
            else:
                for index in _existing(source, start, length):
                    position = max(start, index * _CHUNK)
                    size = min(start + length, (index + 1) * _CHUNK) - position
                    self._copy_pieces(to + position - start, source, position, size)
        else:
            self._copy_pieces(to, source, start, length)

    def _copy_pieces(self, to, source, start, length):
        while length > 0:
            (i, a), (j, b) = divmod(start, _CHUNK), divmod(to, _CHUNK)
            size = min(length, _CHUNK - a, _CHUNK - b)
            old = source.get(i)
            if old is not None:
                self.chunk(j)[b : b + size] = old[a : a + size].ljust(size, b"\0")
            elif j in self.chunks:
                self.chunk(j)[b : b + size] = bytes(size)
            start, to, length = start + size, to + size, length - size

    def copy_rows(self, count, width, to, to_step, source, start, step):
        """Copy `count` rows of `width` bytes, whose starts have the same distance"""
        if not count or not width:
            return
        if width == step == to_step:
            return self.copy_run(to, source, start, count * width)
        touched = _touched(source, start, step, width, count) + _touched(self.chunks, to, to_step, width, count)
        end = 0
        for first, last in sorted(touched):
            first = max(first, end)
            if first >= last:
                continue
            end = last
            segments = (last - first) * (step + to_step) // _CHUNK + 2
            if last - first <= width * segments:
                for row in range(first, last):
                    self.copy_run(to + row * to_step, source, start + row * step, width)
            else:
                for column in range(width):
                    self._copy_column(first, last, to + column, to_step, source, start + column, step)

    def _copy_column(self, row, last, to, to_step, source, start, step):
        """Copy one byte of each row, many of them at once"""
        while row < last:
            i, a = divmod(start + row * step, _CHUNK)
            j, b = divmod(to + row * to_step, _CHUNK)
            count = min(last - row, (_CHUNK - a + step - 1) // step, (_CHUNK - b + to_step - 1) // to_step)
            old = source.get(i)
            if old is not None or j in self.chunks:
                values = (old or _ZEROS)[a : a + (count - 1) * step + 1 : step]
                self.chunk(j)[b : b + (count - 1) * to_step + 1 : to_step] = values.ljust(count, b"\0")
            row += count


def _existing(chunks, start, length):
    """The chunks that a range touches"""
    if not length:
        return []
    indices = range(start // _CHUNK, (start + length - 1) // _CHUNK + 1)
    if len(indices) <= len(chunks):
        return [i for i in indices if i in chunks]
    return sorted(i for i in chunks if i in indices)


def _touched(chunks, start, step, width, count):
    """The rows that have a part in a chunk that exists"""
    result = []
    for index in _existing(chunks, start, (count - 1) * step + width):
        first = max(0, -(-(index * _CHUNK - start - width + 1) // step))
        last = min(count, ((index + 1) * _CHUNK - 1 - start) // step + 1)
        if first < last:
            result.append((first, last))
    return result


class Array:
    """Elements of one type. An array never changes: `updated` and `spliced` return a new one, which shares what is the same.

    `kind` is the type of the elements: bool, u8, u16, u24, u32, u64, i8, i16, i24, i32, i64, f16, f32 or f64. The last
    dimension changes fastest."""

    __slots__ = ("kind", "shape", "_chunks")
    number = 82

    def __init__(self, kind, shape, data=b""):
        """Make an array from bytes, where all numbers are big-endian. Without them, all elements are zero."""
        self.kind = getattr(kind, "kind", kind)
        if self.kind not in _KINDS:
            raise InvalidOperation(f"there is no type of elements {kind!r}")
        self.shape = (shape,) if isinstance(shape, int) else tuple(shape)
        if not 1 <= len(self.shape) <= 8:
            raise InvalidOperation("an array has 1 to 8 dimensions")
        if any(not 0 <= size <= _LARGEST for size in self.shape) or self.nbytes > _LARGEST:
            raise InvalidOperation("the array is too large")
        self._chunks = {}
        if data:
            if len(data) != self.nbytes:
                raise InvalidOperation("the wrong number of elements")
            self._set_blocks([data], len(data))

    def _set_blocks(self, blocks, size):
        for number, block in enumerate(blocks):
            for i in range(0, len(block), _CHUNK):
                chunk = bytes(block[i : i + _CHUNK])
                if not _is_zero(chunk):
                    self._chunks[(number * size + i) // _CHUNK] = chunk

    @classmethod
    def of(cls, kind, values):
        """Make an array from numbers in a list, or in lists of lists, such as the rows of a table"""
        shape, level = [], [values]
        while level and isinstance(level[0], (list, tuple, range)):
            shape.append(len(level[0]))
            if any(len(values) != shape[-1] for values in level):
                raise InvalidOperation("the lists don't have the same length")
            level = [value for values in level for value in values]
        result = cls(kind, shape)
        return cls(result.kind, shape, _to_bytes(result.kind, level))

    def _with_chunks(self, shape, target):
        result = Array(self.kind, shape)
        result._chunks = target.freeze(result.nbytes)
        return result

    @property
    def itemsize(self):
        return _KINDS[self.kind][1]

    @property
    def size(self):
        """The number of elements"""
        return math.prod(self.shape)

    @property
    def nbytes(self):
        return self.size * self.itemsize

    def __len__(self):
        """The size of the first dimension"""
        return self.shape[0]

    def __bool__(self):
        return True

    def blocks(self, size=_CHUNK):
        """The bytes, in parts"""
        for start in range(0, self.nbytes, size):
            yield self._read(start, min(size, self.nbytes - start))

    def _read(self, start, length):
        parts = []
        while length > 0:
            index, a = divmod(start, _CHUNK)
            size = min(length, _CHUNK - a)
            parts.append((self._chunks.get(index) or _ZEROS)[a : a + size])
            start, length = start + size, length - size
        return b"".join(parts)

    def tobytes(self):
        """All elements, big-endian. For NumPy: `np.frombuffer(a.tobytes(), ">i2").reshape(a.shape)`."""
        return self._read(0, self.nbytes)

    def tolist(self):
        """Numbers of Python in lists of lists"""
        values = _from_bytes(self.kind, self.tobytes())
        for size in reversed(self.shape[1:]):
            count = math.prod(self.shape) // size if size else 0
            values = [values[i * size : (i + 1) * size] for i in range(count)] if size else []
            if not size:
                return _empty(self.shape)
        return values

    def __getitem__(self, index):
        """One element, by one number for each dimension"""
        index = index if isinstance(index, tuple) else (index,)
        if len(index) != len(self.shape):
            raise IndexError("an element needs a number for each dimension. `part` returns more than one.")
        position = 0
        for i, size in zip(index, self.shape):
            if not -size <= i < size:
                raise IndexError("outside of the array")
            position = position * size + i % size
        return _from_bytes(self.kind, self._read(position * self.itemsize, self.itemsize))[0]

    __iter__ = None

    def _check_range(self, start, shape):
        if len(start) != len(self.shape) or len(shape) != len(self.shape):
            raise InvalidOperation("the array has another number of dimensions")
        if any(a < 0 or a + n > size for a, n, size in zip(start, shape, self.shape)):
            raise InvalidOperation("the range is outside of the array")

    def part(self, start, shape):
        """A copy of a range, given by its first element and its size in each dimension"""
        self._check_range(start, shape)
        target = _Bytes()
        zeros = (0,) * len(shape)
        _copy_box(target, shape, zeros, self._chunks, self.shape, start, shape, self.itemsize)
        return self._with_chunks(shape, target)

    def updated(self, start, part):
        """With other elements in a range, which begins at `start` and is as large as `part`"""
        if part.kind != self.kind:
            raise InvalidOperation("the array has elements of another type")
        self._check_range(start, part.shape)
        target = _Bytes(self._chunks)
        zeros = (0,) * len(start)
        _copy_box(target, self.shape, start, part._chunks, part.shape, zeros, part.shape, self.itemsize)
        return self._with_chunks(self.shape, target)

    def insert_shape(self, axis, count):
        """The shape of what `spliced` inserts"""
        if not 0 <= axis < len(self.shape):
            raise InvalidOperation("the array has no such axis")
        return self.shape[:axis] + (count,) + self.shape[axis + 1 :]

    def spliced(self, axis, start, remove, part):
        """Without some elements along an axis, and with those of `part` in their place"""
        size = self.shape[axis] if 0 <= axis < len(self.shape) else 0
        insert = part.shape[axis] if len(part.shape) == len(self.shape) else 0
        if part.kind != self.kind or part.shape != self.insert_shape(axis, insert):
            raise InvalidOperation("the new elements have another type or shape")
        if start < 0 or remove < 0 or start + remove > size:
            raise InvalidOperation("the elements to remove are outside of the array")
        shape = self.insert_shape(axis, size - remove + insert)
        Array(self.kind, shape)  # Is it too large?
        rows = math.prod(shape[:axis])
        step = math.prod(shape[axis + 1 :]) * self.itemsize
        old, new = size * step, shape[axis] * step
        target = _Bytes()
        target.copy_rows(rows, start * step, 0, new, self._chunks, 0, old)
        target.copy_rows(rows, insert * step, start * step, new, part._chunks, 0, insert * step)
        end = start + remove
        target.copy_rows(rows, (size - end) * step, (start + insert) * step, new, self._chunks, end * step, old)
        return self._with_chunks(shape, target)

    def ranges(self):
        """Ranges of up to 2^18 elements that have everything that isn't zero, for writing a large array in several steps"""
        if not self._chunks:
            return
        inner = [math.prod(self.shape[i + 1 :]) for i in range(len(self.shape))]
        axis = next(i for i, count in enumerate(inner) if count <= BLOCK)
        count, inner = BLOCK // inner[axis], inner[axis]
        row = self.shape[axis] * inner
        found = set()
        for index, chunk in self._chunks.items():
            position, end = index * _CHUNK // self.itemsize, (index * _CHUNK + len(chunk) - 1) // self.itemsize
            while position <= end:
                number, part = position // row, position % row // (count * inner)
                found.add((number, part))
                position = number * row + min((part + 1) * count * inner, row)
        for number, part in sorted(found):
            start, shape = [0] * len(self.shape), list(self.shape)
            for i in reversed(range(axis)):
                number, start[i] = divmod(number, self.shape[i])
                shape[i] = 1
            start[axis] = part * count
            shape[axis] = min(count, self.shape[axis] - start[axis])
            yield tuple(start), tuple(shape)

    @classmethod
    def read(cls, r):
        kind, count = read_kind(r), r.varint()
        if not 1 <= count <= 8:
            raise InvalidOperation("an array has 1 to 8 dimensions")
        shape = tuple(r.varint() for _ in range(count))
        return cls.unpack(kind, shape, r.varint(), r.data_bytes())

    @classmethod
    def unpack(cls, kind, shape, compression, content):
        result = cls(kind, shape)
        blocks = unpack(compression, content, result.itemsize, result.nbytes)
        if blocks:
            result._set_blocks(blocks, BLOCK * result.itemsize)
        return result

    def pack(self):
        """The compression and the elements, as in a file"""
        if not self._chunks:
            return b"\0\0"
        distance = self.shape[-1] if len(self.shape) > 1 else 1
        return pack(list(self.blocks(BLOCK * self.itemsize)), self.itemsize, distance)

    def encode(self):
        shape = b"".join(map(varint, self.shape))
        return varint(kind_number(self.kind)) + varint(len(self.shape)) + shape + self.pack()

    def __eq__(self, other):
        if not isinstance(other, Array):
            return NotImplemented
        return (self.kind, self.shape, self._chunks) == (other.kind, other.shape, other._chunks)

    __hash__ = None

    def __repr__(self):
        return f"<Array of {'x'.join(map(str, self.shape))} {self.kind}>"


def kind_number(kind):
    return _KINDS[kind][0]


def read_kind(r):
    number = r.varint()
    if number not in _NAMES:
        raise InvalidOperation(f"there is no type of elements {number}")
    return _NAMES[number]


def _copy_box(target, to_shape, to, source, from_shape, start, shape, itemsize):
    """Copy a range from one array into another one"""
    if 0 in shape:
        return
    # The last dimensions are next to each other if they are copied as a whole
    width, to_step, step, axis = itemsize, itemsize, itemsize, len(shape) - 1
    while axis > 0 and shape[axis] == to_shape[axis] == from_shape[axis]:
        width *= shape[axis]
        axis -= 1
    to_step = step = width
    to_offset, offset = to[axis] * to_step, start[axis] * step
    width *= shape[axis]
    if axis == 0:
        return target.copy_run(to_offset, source, offset, width)
    to_step, step = to_step * to_shape[axis], step * from_shape[axis]
    axis -= 1
    rows, to_row, row = shape[axis], to_step, step
    to_offset, offset = to_offset + to[axis] * to_step, offset + start[axis] * step
    outer = []
    for i in reversed(range(axis)):
        to_step, step = to_step * to_shape[i + 1], step * from_shape[i + 1]
        to_offset, offset = to_offset + to[i] * to_step, offset + start[i] * step
        outer.append([(n * to_step, n * step) for n in range(shape[i])] if shape[i] <= _MOST_PARTS else None)
        if math.prod(shape[i:axis]) > _MOST_PARTS:
            if not source and not target.chunks:
                return
            raise TooLarge("the array has too many dimensions with many elements")
    for steps in itertools.product(*outer):
        a, b = to_offset + sum(s[0] for s in steps), offset + sum(s[1] for s in steps)
        target.copy_rows(rows, width, a, to_row, source, b, row)


def _empty(shape):
    return [] if shape[0] == 0 or len(shape) == 1 else [_empty(shape[1:]) for _ in range(shape[0])]


def _from_bytes(kind, data):
    _, size, code = _KINDS[kind]
    if size == 3:
        return [int.from_bytes(data[i : i + 3], "big", signed=code == "t") for i in range(0, len(data), 3)]
    values = struct.unpack(f">{len(data) // size}{code}", data)
    return [v != 0 for v in values] if kind == "bool" else list(values)


def _to_bytes(kind, values):
    _, size, code = _KINDS[kind]
    try:
        if size == 3:
            return b"".join(v.to_bytes(3, "big", signed=code == "t") for v in values)
        if kind == "bool":
            return bytes(1 if v else 0 for v in values)
        return struct.pack(f">{len(values)}{code}", *values)
    except (struct.error, OverflowError) as e:
        raise InvalidOperation(f"an element doesn't fit into {kind}: {e}") from None

