"""BLAKE3 with 32 bytes, which is not in the standard library.

If the package `blake3` is installed, this uses it. Otherwise, it computes the hash with the integers of Python, which can have
any size: one of them holds the same word of up to 1024 chunks, in 64 bits each, so one addition is 1024 additions."""

import sys
from array import array

try:
    from blake3 import blake3 as _blake3
except ImportError:
    _blake3 = None

_IV = (0x6A09E667, 0xBB67AE85, 0x3C6EF372, 0xA54FF53A, 0x510E527F, 0x9B05688C, 0x1F83D9AB, 0x5BE0CD19)
_PERMUTATION = (2, 6, 3, 10, 7, 0, 4, 13, 1, 11, 12, 5, 9, 14, 15, 8)
_START, _END, _PARENT, _ROOT = 1, 2, 4, 8
_CHUNK = 1024
_LANES = 1024


def _rounds():
    order = tuple(range(16))
    for _ in range(7):
        mixes = ((0, 4, 8, 12), (1, 5, 9, 13), (2, 6, 10, 14), (3, 7, 11, 15))
        mixes += ((0, 5, 10, 15), (1, 6, 11, 12), (2, 7, 8, 13), (3, 4, 9, 14))
        for i, mix in enumerate(mixes):
            yield *mix, order[2 * i], order[2 * i + 1]
        order = tuple(order[p] for p in _PERMUTATION)


_ROUNDS = tuple(_rounds())


def _ones(count):
    """The number 1 in every lane"""
    return int.from_bytes(b"\1\0\0\0\0\0\0\0" * count, "little")


def _lanes(values):
    if sys.byteorder == "big":
        values.byteswap()
    return int.from_bytes(values.tobytes(), "little")


def _compress(state, message, counters, length, flags, one):
    """Compress one block in each lane"""
    mask = one * 0xFFFFFFFF
    v = [*state, *(one * i for i in _IV[:4]), counters & mask, counters >> 32 & mask, one * length, one * flags]
    for a, b, c, d, x, y in _ROUNDS:
        va, vb, vc, vd = v[a], v[b], v[c], v[d]
        va = va + vb + message[x] & mask
        vd ^= va
        vd = (vd >> 16 | vd << 16) & mask
        vc = vc + vd & mask
        vb ^= vc
        vb = (vb >> 12 | vb << 20) & mask
        va = va + vb + message[y] & mask
        vd ^= va
        vd = (vd >> 8 | vd << 24) & mask
        vc = vc + vd & mask
        vb ^= vc
        vb = (vb >> 7 | vb << 25) & mask
        v[a], v[b], v[c], v[d] = va, vb, vc, vd
    return [v[i] ^ v[i + 8] for i in range(8)]


def _words(data):
    words = array("I")
    words.frombytes(data)
    if sys.byteorder == "big":
        words.byteswap()
    return words


def _split(state, count):
    """The words of all lanes, as eight lists"""
    result = []
    for word in state:
        words = array("Q", word.to_bytes(8 * count, "little"))
        if sys.byteorder == "big":
            words.byteswap()
        result.append(words)
    return result


def _whole_chunks(data, first, count):
    one = _ones(count)
    words = _words(data)
    counters = _lanes(array("Q", range(first, first + count)))
    state = [one * i for i in _IV]
    for block in range(16):
        message = [_lanes(array("Q", words[block * 16 + i :: 256])) for i in range(16)]
        flags = _START if block == 0 else _END if block == 15 else 0
        state = _compress(state, message, counters, 64, flags, one)
    return _split(state, count)


def _last_chunk(data, index, is_root):
    """A chunk that may be shorter, or the only one"""
    state = list(_IV)
    for start in range(0, max(len(data), 1), 64):
        block = data[start : start + 64]
        is_last = start + 64 >= len(data)
        flags = (_START if start == 0 else 0) | (_END if is_last else 0) | (_ROOT if is_last and is_root else 0)
        state = _compress(state, list(_words(block.ljust(64, b"\0"))), index, len(block), flags, 1)
    return [array("Q", [word]) for word in state]


def blake3(data):
    if _blake3:
        return _blake3(data).digest()
    data = memoryview(data)
    # Only full chunks behind which there is something else
    whole = max(len(data) - 1, 0) // _CHUNK
    level = [array("Q") for _ in range(8)]
    for first in range(0, whole, _LANES):
        count = min(_LANES, whole - first)
        chunks = _whole_chunks(data[first * _CHUNK : (first + count) * _CHUNK], first, count)
        for words, new in zip(level, chunks):
            words.extend(new)
    last = _last_chunk(bytes(data[whole * _CHUNK :]), whole, whole == 0)
    for words, new in zip(level, last):
        words.extend(new)

    # Two neighbours have a parent, and the last one goes to the next level if it is alone
    while (count := len(level[0])) > 1:
        pairs = count // 2
        one = _ones(pairs)
        message = [_lanes(words[side : 2 * pairs : 2]) for side in (0, 1) for words in level]
        flags = _PARENT | (_ROOT if count == 2 else 0)
        parents = _split(_compress([one * i for i in _IV], message, 0, 64, flags, one), pairs)
        if count % 2:
            for words, old in zip(parents, level):
                words.append(old[-1])
        level = parents
    return b"".join(words[0].to_bytes(4, "little") for words in level)
