"""Save variables to look at them later. See `docs/saving-variables.md` in binc-rs for what is in the file."""

import contextlib
import enum
import os
import sys
import threading
import time
import warnings
from dataclasses import fields, is_dataclass
from datetime import date, timedelta
from uuid import UUID

from . import operations as ops
from .arrays import Array
from .document import HEADER, Document
from .encoding import FIRST_ALIAS
from .errors import BincError, InUse, InvalidOperation
from .files import _close, _lock
from .numbers import Float, Integer
from .texts import Text
from .times import Time, now
from .values import Image, Reference, convert

DOCUMENT_TYPE = "urn:uuid:5b0e7c52-7d1c-4b53-9d5e-3f7a1f0c8a46"
MOST_NODES = 10_000
"""After so many nodes in one call, the rest is left out"""
DEEPEST = 20
MOST_NAMES = 100
"""A dictionary with more keys than this has a node for each. Names of attributes stay in a document for ever."""
WAIT = 2.0
"""How many seconds to wait for another program that has the file open"""

_writers = {}
_writers_lock = threading.RLock()


def save(path, label=None, /, **variables):
    """Add variables to a file, to look at them later:

        binc.save("debug.binc", step=step, weights=weights)

    Each call adds a node with the time and the line of the program. Numbers, texts and arrays, also those of NumPy, are attributes
    of it, and everything else is in nodes below. With `**locals()`, all variables of a function are saved. The file is complete
    after each call.

    Anything can be saved: what the format has nothing for is saved as its `repr`."""
    frame = sys._getframe(1)
    code = frame.f_code
    file = os.path.basename(code.co_filename)
    place = f"{file}:{frame.f_lineno}"
    if label is None:
        label = file if code.co_name == "<module>" else code.co_qualname
    del frame
    path = os.path.realpath(path)
    with _writers_lock:
        writer = _writers.get(path)
        if writer is None:
            writer = _writers[path] = _Writer(path)
        writer.add(str(label), place, variables)


class _Writer:
    """Adds to a file without keeping its contents in memory, only the names and the last ids"""

    def __init__(self, path):
        self.path = path
        self.asked_for = path
        self.stamp = None  # What the file was like after the last call

    def add(self, label, place, variables):
        file = self._open()
        try:
            self._look(file)
            entry = _Entry(self)
            entry.add(label, place, variables)
            header = ops.Transaction(len(entry.operations), None, now(), "", "")
            data = header.encode() + b"".join(entry.operations)
            if self.end == 0:
                data = HEADER + data
            try:
                file.seek(self.end)
                rest = memoryview(data)
                while rest:
                    rest = rest[file.write(rest) :]
                file.truncate()
            except OSError:
                # The disk may be full. Leave the file as it was.
                with contextlib.suppress(OSError):
                    file.truncate(self.end)
                raise
            self.end += len(data)
            self.entries += 1
            self.types, self.attributes, self.last_node = entry.types, entry.attributes, entry.last_node
            self.stamp = self._stamp(file)
        except BaseException:
            self.stamp = None
            raise
        finally:
            _close(file)

    def _open(self):
        """Open and lock the file. If another program keeps it open, such as an explorer, take another one: nothing should be lost
        only because somebody looks at it."""
        number = 1
        end = time.monotonic() + WAIT
        while True:
            file = open(os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o666), "r+b", buffering=0)
            try:
                _lock(file)
                if self._is_current(file):
                    return file
                _close(file)  # Somebody has deleted or replaced it in this moment
                continue
            except InUse:
                file.close()
            except BaseException:
                file.close()
                raise
            if time.monotonic() < end:
                time.sleep(0.01)
                continue
            number += 1
            start, extension = os.path.splitext(self.asked_for)
            old, self.path, self.stamp = self.path, f"{start} {number}{extension}", None
            warnings.warn(f"{old} is open in another program, so this is saved in {self.path}", stacklevel=4)

    def _is_current(self, file):
        try:
            return os.path.samestat(os.stat(self.path), os.fstat(file.fileno()))
        except FileNotFoundError:
            return False

    @staticmethod
    def _stamp(file):
        s = os.fstat(file.fileno())
        return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns

    def _look(self, file):
        """Find out what is in the file, unless it is as the last call has left it"""
        if self.stamp is not None and self.stamp == self._stamp(file):
            return
        self.end = self.entries = self.last_node = 0
        self.types, self.attributes = ({}, 0), ({}, -1)
        file.seek(0)
        data = file.read()
        if HEADER.startswith(data):
            return
        document = Document.from_bytes(data)
        if document.is_torn and len(document.to_bytes()) == len(HEADER):
            return  # A program was interrupted in the very first call
        if document.type != DOCUMENT_TYPE:
            raise BincError(f"{self.path} is a document of another kind. Variables are only added to files that `save` has made.")
        if document.read_only:
            raise BincError(f"{self.path} can't be changed: {document.read_only}")
        state = document._state
        self.end = len(document.to_bytes())  # Without what was written only in part when a program was interrupted
        self.entries = len(state.nodes[0].children)
        self.types = dict(state.types.by_name), state.types.last
        self.attributes = dict(state.attributes.by_name), state.attributes.last
        self.last_node = state.last_node


class _Entry:
    """Turns the variables of one call into operations"""

    def __init__(self, writer):
        self.operations = []
        self.types = dict(writer.types[0]), writer.types[1]
        self.attributes = dict(writer.attributes[0]), writer.attributes[1]
        self.last_node = writer.last_node
        self.index = writer.entries
        self.is_new = writer.end == 0
        self.left = MOST_NODES
        self.seen = {}  # The nodes of objects by their `id`, and the objects, so that no other one gets the same `id`

    def add(self, label, place, variables):
        if self.is_new:
            self._set(0, "binc.type", DOCUMENT_TYPE)
        node = self._node(0, self.index, "saved", label)
        self._set(node, "saved.time", Time(Time.MOMENT, now()))
        self._set(node, "saved.place", place)
        self._members(node, variables.items(), 0)

    # Operations

    def _name(self, names, name, operation):
        by_name, last = names
        id = by_name.get(name)
        if id is None:
            id = last + 1
            by_name[name] = id
            names = by_name, id
            self.operations.append(operation(id, name).encode())
        return id, names

    def _node(self, parent, index, type, name):
        type, self.types = self._name(self.types, _text(type), ops.DefineTypeName)
        self.last_node += 1
        if self.last_node >= FIRST_ALIAS:
            raise InvalidOperation("the file has too many nodes")
        self.operations.append(ops.AddNode(self.last_node, type, parent, index).encode())
        if name:
            self.operations.append(ops.SetName(self.last_node, _text(name)).encode())
        return self.last_node

    def _set(self, node, name, value):
        attribute, self.attributes = self._name(self.attributes, _text(name), ops.DefineAttributeName)
        self.operations.append(ops.SetAttribute(node, attribute, value).encode())

    # Values

    def _members(self, node, members, depth):
        """Values become attributes, and what has parts becomes nodes, in the order in which they are"""
        index = 0
        for name, value in members:
            simple = _simple(value)
            if simple is not None:
                self._set(node, name, simple)
            else:
                self._add(node, index, name, value, depth + 1)
                index += 1

    def _items(self, node, items, depth):
        """A node for each, if there are too many for names or if they have none"""
        for index, (name, value) in enumerate(items):
            if self.left <= 0:
                self._node(node, index, "more", "…")
                return
            simple = _simple(value)
            if simple is not None:
                self.left -= 1
                self._set(self._node(node, index, "item", name), "value", simple)
            else:
                self._add(node, index, name, value, depth + 1)

    def _add(self, parent, index, name, value, depth):
        if self.left <= 0:
            self._node(parent, index, "more", name)
            return
        self.left -= 1
        kind = type(value).__name__
        if value is None:
            self._node(parent, index, "None", name)
            return
        if id(value) in self.seen:
            node = self._node(parent, index, kind, name)
            self._set(node, "same", Reference(self.seen[id(value)][0]))
            return
        if depth > DEEPEST:
            self._node(parent, index, "more", name)
            return
        try:
            what, parts = _parts(value)
        except Exception:
            what = None  # Something in the object failed
        node = self._node(parent, index, kind, name)
        self.seen[id(value)] = node, value
        if what is None:
            self._set(node, "value", _repr(value))
        elif what == "members":
            self._members(node, parts, depth)
        else:
            self._items(node, parts, depth)


def _text(value):
    return str(value).encode("utf-8", "replace").decode("utf-8")


def _repr(value):
    try:
        text = repr(value)
    except Exception as e:
        text = f"<{type(value).__name__}, and repr failed: {type(e).__name__}>"
    return _text(text if len(text) <= 10_000 else text[:10_000] + "…")


def _simple(value):
    """The value of an attribute, or `None` if it needs a node"""
    if value is None:
        return None
    kind = type(value)
    if kind is str:
        return _text(value)
    if kind in (Text, Reference):
        return str(value)  # Ids of another document mean nothing here
    if kind in (bool, bytes, UUID, Time, Image, Array) or isinstance(value, (Integer, Float)):
        return value
    if isinstance(value, enum.Enum):
        return _text(value)
    try:
        if isinstance(value, (int, float, str, bytearray, memoryview, date, timedelta)):
            return convert(value) if not isinstance(value, str) else _text(value)
        if kind in (list, tuple, range):
            return _numbers(value)
        if hasattr(value, "dtype") or hasattr(value, "__array__"):
            return _from_numpy(value)
    except Exception:
        return _repr(value) if isinstance(value, (int, date, timedelta)) else None
    return None


def _numbers(values):
    """A list of numbers, or a table of them, is an array"""
    if not values:
        return None
    first = values[0]
    while type(first) in (list, tuple, range) and first:
        first = first[0]
    if type(first) not in (bool, int, float):
        return None
    flat, kinds = list(values), set()
    while type(flat[0]) in (list, tuple, range):
        if not all(type(v) in (list, tuple, range) for v in flat):
            return None
        flat = [v for row in flat for v in row]
        if not flat:
            return None
    kinds = set(map(type, flat))
    if kinds == {bool}:
        return Array.of("bool", values)
    if kinds == {int}:
        low, high = min(flat), max(flat)
        return Array.of("u64" if low >= 0 and high >= 1 << 63 else "i64", values)
    if kinds == {float} or (kinds == {int, float} and max(abs(v) for v in flat if type(v) is int) <= 1 << 53):
        return Array.of("f64", values)
    return None


_KINDS = {"b": "bool", "i": "i", "u": "u", "f": "f"}


def _from_numpy(value):
    """Arrays and numbers of NumPy, and what can become one, such as tensors of PyTorch. NumPy isn't imported here."""
    array = value
    if not (hasattr(array, "astype") and hasattr(array, "tobytes")):
        for step in ("detach", "cpu"):
            array = getattr(array, step)() if hasattr(array, step) else array
        array = array.__array__()
    dtype = array.dtype
    kind = getattr(dtype, "kind", "")
    if kind in "mM" and array.shape == () and not isinstance(array.item(), int):
        return convert(array.item())
    if kind not in _KINDS or dtype.itemsize > 8:
        return None
    if array.shape == ():
        item = array.item()
        if kind == "b":
            return item
        from . import numbers

        number = getattr(numbers, f"{kind.upper()}{dtype.itemsize * 8}", None)
        return number(item) if number else convert(item)
    if len(array.shape) > 8:
        return None
    name = "bool" if kind == "b" else f"{kind}{dtype.itemsize * 8}"
    return Array(name, array.shape, array.astype(dtype.newbyteorder(">"), copy=False).tobytes())


def _parts(value):
    """The parts of something: "members" with names, or "items", of which there can be many"""
    if isinstance(value, dict):
        items = value.items()
        if len(value) <= MOST_NAMES and all(type(k) is str and k for k in value):
            return "members", items
        return "items", ((k if type(k) is str else _repr(k), v) for k, v in items)
    if isinstance(value, tuple) and hasattr(value, "_fields"):
        return "members", zip(value._fields, value, strict=False)
    if isinstance(value, (list, tuple, set, frozenset, range)) or type(value).__name__ == "deque":
        return "items", (("", v) for v in value)
    if isinstance(value, complex):
        return "members", (("real", value.real), ("imag", value.imag))
    if is_dataclass(value) and not isinstance(value, type):
        return "members", ((f.name, getattr(value, f.name, None)) for f in fields(value))
    dtype = getattr(value, "dtype", None)
    if dtype is not None and hasattr(value, "tolist"):
        if getattr(dtype, "names", None):
            return "members", ((name, value[name]) for name in dtype.names)
        if getattr(dtype, "kind", "") == "c":
            return "members", (("real", value.real), ("imag", value.imag))
        rest = value.tolist()
        if isinstance(rest, list):
            return "items", (("", str(v) if dtype.kind in "mM" else v) for v in rest)
        return None, None
    if hasattr(value, "columns") and hasattr(value, "items") and hasattr(value, "index"):
        # A table of pandas
        return "members", [("index", value.index), *((str(name), column) for name, column in value.items())]
    if isinstance(value, type) or callable(value) or type(value).__module__ in ("builtins", "_io"):
        return None, None
    names = list(getattr(value, "__dict__", ()))
    for cls in type(value).__mro__:
        slots = cls.__dict__.get("__slots__", ())
        names += [slots] if isinstance(slots, str) else [s for s in slots if s not in ("__dict__", "__weakref__")]
    if not names or len(names) > MOST_NAMES or type(value).__module__.split(".")[0] in sys.stdlib_module_names:
        return None, None
    missing = object()
    found = ((name, getattr(value, name, missing)) for name in names)
    return "members", [(name, v) for name, v in found if v is not missing]
