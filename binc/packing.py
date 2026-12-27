"""The elements of arrays as they are in files: in blocks of Zstandard, which don't depend on each other (SP10)"""

import operator
import os
from array import array
from concurrent.futures import ThreadPoolExecutor
from itertools import accumulate

from .encoding import Reader, sized, varint
from .errors import InvalidOperation, MissingLibrary

try:
    from compression import zstd
except ImportError:
    try:
        from backports import zstd
    except ImportError:
        zstd = None

BLOCK = 1 << 18  # Elements
_NONE, _ZSTD, _DIFFERENCES = range(3)
_LARGEST_WINDOW = 13 << 3  # 8 MB, in the second byte of the header of a frame


def _in_parallel(function, items):
    """Zstandard doesn't hold the lock of Python, so threads help"""
    if len(items) < 2:
        return list(map(function, items))
    with ThreadPoolExecutor(min(len(items), os.cpu_count() or 1)) as pool:
        return list(pool.map(function, items))


def _decompress(frame, length):
    """The content of exactly one frame without a dictionary"""
    if len(frame) < 6 or frame[:4] != b"\x28\xb5\x2f\xfd" or frame[4] & 0b1011:
        raise InvalidOperation("not a frame of Zstandard, or one with a dictionary")
    if not frame[4] & 0x20 and frame[5] > _LARGEST_WINDOW:
        raise InvalidOperation("the window of the frame is too large")
    try:
        if zstd.get_frame_info(frame).decompressed_size not in (None, length):
            raise InvalidOperation("the wrong number of elements")
        stream = zstd.ZstdDecompressor()
        content = stream.decompress(frame, length + 1)
        if not stream.eof and not stream.needs_input:
            content += stream.decompress(b"", 1)
    except zstd.ZstdError:
        raise InvalidOperation("a block is damaged") from None
    if not stream.eof or stream.unused_data or len(content) != length:
        raise InvalidOperation("a block is not one complete frame with all elements")
    return content


def _read_integers(data, width):
    """Big-endian elements with 1, 2, 3, 4 or 8 bytes"""
    if width == 1:
        return array("B", data)
    count = len(data) // width
    size = 4 if width == 3 else width
    # In the order of this computer, byte by byte
    result = bytearray(count * size)
    for i in range(width):
        result[_place(i, width, size) :: size] = data[i::width]
    return array(_CODES[size], bytes(result))


def _planes(values, width):
    """The bytes of 64-bit integers, the most significant ones of an element first, sorted by their place in the element"""
    raw = array("q" if isinstance(values, map) else "Q", values).tobytes()
    return [raw[_place(i, width, 8) :: 8] for i in range(width)]


def _place(index, width, size):
    """Where a byte of a big-endian number is in a number of this computer, which has `size` bytes"""
    return width - 1 - index if _IS_LITTLE else size - width + index


_IS_LITTLE = array("H", [1]).tobytes()[0] == 1
_CODES = {2: "H", 4: "I", 8: "Q"}


def _split(data, width, distance):
    """Replace each element by its difference to the one that is `distance` before it, and sort the bytes by their place"""
    values = _read_integers(data, width)
    if distance < len(values):
        differences = map(operator.sub, values[distance:], values)
        if width == 8:
            mask = (1 << 64) - 1
            values = array("Q", list(values[:distance]) + [d & mask for d in differences])
            return b"".join(_planes(values, width))
        first = _planes(values[:distance], width)
        return b"".join(a + b for a, b in zip(first, _planes(differences, width)))
    return b"".join(_planes(values, width))


def _join(data, width, distance):
    """The opposite of `_split`"""
    count = len(data) // width
    size = 4 if width == 3 else width
    raw = bytearray(count * size)
    for i in range(width):
        raw[_place(i, width, size) :: size] = data[i * count : (i + 1) * count]
    values = array(_CODES[size], bytes(raw)) if size > 1 else array("B", raw)
    mask = (1 << 8 * width) - 1
    result = array("Q", bytes(8 * count))
    if distance <= 512:
        for channel in range(min(distance, count)):
            sums = accumulate(values[channel::distance])
            # The sums of smaller ones fit into 64 bits, since there are at most 2^18
            result[channel::distance] = array("Q", [s & mask for s in sums] if width == 8 else sums)
    else:
        row = [0] * distance
        for start in range(0, count, distance):
            row = [(a + b) & mask for a, b in zip(row, values[start : start + distance])]
            result[start : start + len(row)] = array("Q", row)
    output = bytearray(count * width)
    for i, plane in enumerate(_planes(result, width)):
        output[i::width] = plane
    return bytes(output)


def unpack(compression, content, width, length):
    """Read elements with `length` bytes, as a list of blocks, or `None` if all are zero"""
    if compression == _NONE:
        if not content:
            return None
        if len(content) != length:
            raise InvalidOperation("the wrong number of elements")
        size = BLOCK * width
        return [content[i : i + size] for i in range(0, length, size)]
    if compression not in (_ZSTD, _DIFFERENCES):
        raise InvalidOperation("an unknown compression")
    r = Reader(content)
    distance = r.varint() if compression == _DIFFERENCES else 1
    if distance == 0:
        raise InvalidOperation("the distance is 0")
    blocks = []
    while length > 0:
        size = min(BLOCK * width, length)
        blocks.append((r.data_bytes(), size))
        length -= size
    if r.rest:
        raise InvalidOperation("there are more blocks than expected")
    if blocks and not zstd:
        raise MissingLibrary(
            "the document has compressed arrays. They need Python 3.14, or the package `backports.zstd`."
        )

    def read(block):
        data = _decompress(*block)
        return data if compression == _ZSTD else _join(data, width, min(distance, BLOCK))

    return _in_parallel(read, blocks)


def pack(blocks, width, distance):
    """Elements as they are written: the compression, and the bytes with their number. Takes whatever is smallest."""
    length = sum(map(len, blocks))
    if not zstd or length < 32:
        return b"\0" + sized(b"".join(blocks))
    # What is best for one block is most likely best for all
    sample = blocks[len(blocks) // 2]
    is_plain = len(zstd.compress(sample)) <= len(zstd.compress(_split(sample, width, distance)))

    def write(block):
        return sized(zstd.compress(block if is_plain else _split(block, width, distance)))

    content = (b"" if is_plain else varint(distance)) + b"".join(_in_parallel(write, blocks))
    if len(content) >= length:
        return b"\0" + sized(b"".join(blocks))
    return varint(_ZSTD if is_plain else _DIFFERENCES) + sized(content)
