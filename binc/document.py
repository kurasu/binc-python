"""A document: the operations of its file, and the state that they lead to"""

import os
from array import array
from bisect import bisect_right
from collections import deque
from contextlib import contextmanager
from urllib.parse import unquote, urlsplit
from uuid import UUID, uuid4

from . import operations as ops
from .encoding import Reader, read_frame
from .errors import BincError, DamagedFile, InvalidOperation, NewerVersion, NotBinc, ReadOnly
from .files import OpenFile
from .hashing import blake3
from .nodes import Comment, Node
from .state import State
from .times import now, timestamp
from .values import Reference

MAGIC = b"binc"
HEADER = MAGIC + b"\0\0\0\1"
COMPACTED = "Earlier history was removed"  # The message of the transactions that `compact` writes. Undo stops there.
CHECKPOINT_DISTANCE = 1 << 20
_HISTORY = (ops.TRANSACTION, ops.CHECKPOINT, ops.SNAPSHOT)


class Problem:
    """What is wrong with a file. `kind` is `invalid` or `checkpoint`, and `operation` the number of the operation, from 1.

    With `is_newer`, the file is not damaged, but there is something before that operation that only a newer version knows."""

    def __init__(self, kind, operation, reason, is_newer=False):
        self.kind, self.operation, self.reason, self.is_newer = kind, operation, reason, is_newer

    def __str__(self):
        if self.is_newer:
            return f"a newer version of binc is needed to read operation {self.operation} and what follows: {self.reason}"
        return f"operation {self.operation}: {self.reason}"


class Change:
    """A part of the history: a transaction, or a single operation. `start` and `end` are the revisions before and after it."""

    def __init__(self, data, start, end):
        self._data = data
        self.start, self.end = start, end
        number, position, stop = read_frame(data, 0)
        first = ops.READ[number](Reader(data, position, stop)) if number in _HISTORY else None
        self._first = stop if number == ops.TRANSACTION else 0
        self.kind = {ops.CHECKPOINT: "checkpoint", ops.SNAPSHOT: "snapshot"}.get(number, "transaction")
        self.id = getattr(first, "id", None)
        self.time = getattr(first, "time", 0)
        """Milliseconds since 1970, or 0 if it is unknown"""
        self.author = getattr(first, "author", "")
        self.message = getattr(first, "message", "")

    @property
    def operations(self):
        """The operations, without the one that starts the transaction"""
        return [ops.read_operation(number, r) for number, r in _operations(self._data, self._first)]

    def __repr__(self):
        return f"<{self.kind} {self.start}–{self.end} {self.author!r} {self.message!r}>"


def _operations(data, position=0):
    """The numbers of operations, and readers for what is in them"""
    while position < len(data):
        number, start, position = read_frame(data, position)
        yield number, Reader(data, start, position)


def _is_change(number):
    """Whether undo should stop at an operation"""
    return number not in _HISTORY and (number in ops.READ or not 160 <= number <= 191)


class _Edit:
    """A transaction that isn't finished"""

    def __init__(self, state):
        self.state = state
        self.log, self.encoded, self.lasts = [], [], state.lasts()

    def mark(self):
        return len(self.log), len(self.encoded), self.state.lasts()

    def apply(self, operation):
        encoded = operation.encode()
        operation.apply(self.state, self.log)
        self.encoded.append(encoded)

    def roll_back(self, mark):
        steps, count, lasts = mark
        _take_back(self.state, self.log[steps:], lasts)
        del self.log[steps:], self.encoded[count:]


def _take_back(state, log, lasts):
    for step in reversed(log):
        step()
    state.restore_lasts(lasts)


class Document:
    """A tree of nodes with its history. Everything starts at `root`.

    Changes are transactions, which either happen as a whole or not at all:

        with document.transaction("Add milk", author="ann"):
            item = document.root.add("item", name="Milk")
            item["amount"] = 2

    A change outside of that is a transaction of its own."""

    def __init__(self):
        self._data = bytearray(HEADER)
        # For each transaction, where it ends in the file, and the revision there
        self._ends = array("Q")
        self._revisions = array("Q")
        self._checkpoints = array("Q")  # Where they start
        self._state = State()
        self._fixed = len(HEADER)  # Undo removes nothing before this
        self._beginning = len(HEADER)  # and doesn't go back further than this
        self._logs = deque(maxlen=1000)
        self._logged_until = len(HEADER)  # What the state belongs to
        self._undone = []
        self._same = {}  # The state at a position is the same as at an earlier one, because everything between was undone
        self._edit = None
        self._hash = None
        self._file = None
        self._has_unknown = False
        self.problem = None
        """A `Problem`, if the document is from a damaged file that was opened with `strict=False`"""
        self.is_torn = False
        """Whether the end of the file was missing, because a program was interrupted. That part is left out."""
        self.read_only = None
        """Why the document can't be edited, or `None`"""
        self.shared = False
        """If this is set, undo never removes anything from the history, but adds edits that reverse others"""

    # Files

    @classmethod
    def open(cls, path, *, read_only=False, strict=True):
        """Open a file. It is locked until `close`, unless it is only read.

        A damaged file raises `DamagedFile`, and one that can't be read without a newer version `NewerVersion`. With
        `strict=False`, the document has everything up to there, and is read-only."""
        if read_only:
            with open(path, "rb") as f:
                self = cls.from_bytes(f.read(), strict=strict)
            self.read_only = self.read_only or "it was opened only for reading"
            self._path = os.path.realpath(path)
            return self
        file, data = OpenFile.open(path)
        try:
            self = cls.from_bytes(data, strict=strict)
        except BaseException:
            file.close()
            raise
        self._file = file
        return self

    @classmethod
    def from_bytes(cls, data, *, strict=True):
        """Read a document from the contents of a file"""
        data = bytes(data)
        if data[:4] != MAGIC or len(data) < 8:
            raise NotBinc("this is not a binc file")
        if data[:8] != HEADER:
            version = int.from_bytes(data[4:8], "big")
            if version > 1:
                raise NewerVersion(f"the file has version {version} of binc, and needs a newer program")
            raise NotBinc(f"there is no version {version} of binc")
        self = cls()
        self._read(data)
        if self.problem and strict:
            raise NewerVersion(str(self.problem)) if self.problem.is_newer else DamagedFile(self.problem)
        return self

    def to_bytes(self):
        """The contents of the file"""
        return bytes(self._data)

    @property
    def path(self):
        """The path of the file, or `None`"""
        return self._file.path if self._file else self._path

    _path = None

    def save(self, path=None, *, overwrite=False):
        """Save the document. A new document needs a path. With another path than before, the document goes on there."""
        if self._edit:
            raise BincError("the transaction isn't finished")
        path = path and os.path.realpath(path)
        if path is None or (self._file and path == self._file.path):
            if not self._file:
                raise ReadOnly(self.read_only) if self.read_only else ValueError("where should it be saved?")
            if self.problem:
                raise ReadOnly(f"{self.read_only}. Save the document at another path, or keep the file as it is.")
            self._add_checkpoint_if_needed()
            self._file.save(self._data)
            return
        self._add_checkpoint_if_needed()
        file = OpenFile.create(path, self._data, overwrite)
        self.close()
        self._file = file

    def close(self):
        """Let other programs use the file. What isn't saved is only in memory."""
        if self._file:
            self._path = self._file.path
            self._file.close()
            self._file = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _add_checkpoint_if_needed(self):
        if not self.read_only and len(self._data) - self._piece() >= CHECKPOINT_DISTANCE:
            self.add_checkpoint()

    # Reading

    def _read(self, data):
        state, read = self._state, ops.READ
        position = boundary = len(HEADER)
        piece = revision = missing = 0
        checkpoints, problem, is_newer, wrong = [], None, False, None
        last_read = 0  # The last operation that could be read. Whether it is valid can depend on unknown ones.
        end = len(data)
        while position < end:
            try:
                number, start, stop = read_frame(data, position)
            except IndexError:
                self.is_torn = True
                break
            revision += 1
            r = Reader(data, start, stop)
            count = 0
            try:
                reader = read.get(number)
                if reader is None:
                    self._has_unknown = True
                    if not 160 <= number <= 191:
                        is_newer = True
                    fixed = stop
                else:
                    operation = reader(r)
                    if stop != r.position:
                        self._has_unknown = True
                    if number not in _HISTORY:
                        last_read = revision
                        operation.apply(state)
                    elif missing:
                        raise InvalidOperation("this is not allowed inside of a transaction")
                    elif number == ops.TRANSACTION:
                        count = operation.count
                    elif number == ops.CHECKPOINT:
                        if wrong is None and blake3(memoryview(data)[piece:position]) != operation.hash:
                            wrong = position, revision
                        piece = position
                        checkpoints.append(position)
                    if number == ops.SNAPSHOT:
                        fixed = stop
                    else:
                        fixed = 0
            except InvalidOperation as e:
                problem = Problem("invalid", revision, str(e), is_newer and last_read == revision)
                break
            position = stop
            if fixed:
                self._fixed = fixed
            if missing:
                missing -= 1
            else:
                missing = count
            if not missing:
                boundary = position
                self._ends.append(position)
                self._revisions.append(revision)
        if missing and not problem:
            self.is_torn = True

        self._data = bytearray(data[:boundary])
        self._checkpoints.extend(p for p in checkpoints if p < boundary)
        self._fixed = min(self._fixed, boundary)
        self._logged_until = boundary
        if problem or missing:
            # Without the last transaction, of which some operations may have been applied
            self._rebuild(boundary)
            self._find_unknown()
        if wrong and wrong[0] < boundary:
            reason = "the checkpoint doesn't match, so something before it is damaged"
            problem = Problem("checkpoint", wrong[1], reason)
        self.problem = problem
        if problem:
            self.read_only = str(problem) if problem.is_newer else f"the file is damaged ({problem})"
        elif not self.is_complete:
            self.read_only = "it was edited with a newer version of binc, and could be damaged here"
        for change in self.history():
            if change.kind == "transaction" and not change.author and change.message.startswith(COMPACTED):
                self._beginning = self._ends[bisect_right(self._revisions, change.end) - 1]
            elif change.kind != "checkpoint":
                break

    def _find_unknown(self):
        """What is unknown in the part of the file that is used"""
        self._has_unknown, self._fixed = False, len(HEADER)
        for number, r in _operations(bytes(self._data), len(HEADER)):
            end = r.end
            if number not in ops.READ:
                self._has_unknown = True
            else:
                ops.read_operation(number, r)
                self._has_unknown |= r.rest > 0
            if number not in ops.READ or number == ops.SNAPSHOT:
                self._fixed = end

    @property
    def is_complete(self):
        """Whether this library knows all operations that may have changed the document. If not, something may be missing."""
        if self._has_unknown and self._incomplete is None:
            numbers = (number for number, _ in _operations(bytes(self._data), len(HEADER)))
            self._incomplete = any(n not in ops.READ and not 160 <= n <= 191 for n in numbers)
        return not (self._has_unknown and self._incomplete)

    _incomplete = None

    # Nodes

    @property
    def root(self):
        """The root node, which has everything else below it, and the attributes of the document"""
        return Node(self, 0)

    def node(self, id):
        """The node with an id"""
        self._state.node(id)
        return Node(self, id)

    def find(self, type=None, name=None):
        """All nodes with a type, a name, or both, in the order of the tree"""
        for node in self.root.walk():
            if (type is None or node.type == type) and (name is None or node.name == name):
                yield node

    def follow(self, reference):
        """The node of this document that a reference means, or `None` if it is gone or in another document"""
        is_here = reference.source == 0 and reference.node in self._state.nodes
        return Node(self, reference.node) if is_here else None

    @property
    def types(self):
        """The names of types, by id"""
        return dict(self._state.types.by_id)

    @property
    def attributes(self):
        """The names of attributes, by id"""
        return dict(self._state.attributes.by_id)

    @property
    def tags(self):
        """The names of tags, by id"""
        return dict(self._state.tags.by_id)

    def _name_id(self, kind, name):
        """The id of a type, an attribute or a tag. It gets one if it is new. Numbers are ids already."""
        if isinstance(name, int):
            return int(name)
        names = getattr(self._state, kind)
        id = names.by_name.get(name)
        if id is None:
            id = names.last + 1
            define = {"types": ops.DefineTypeName, "attributes": ops.DefineAttributeName, "tags": ops.DefineTagName}
            self.apply(define[kind](id, name))
        return id

    # Comments

    @property
    def comments(self):
        """All comments that weren't removed and whose node exists, in the order in which they were written"""
        shown = (c for _, c in sorted(self._state.comments.items()) if self._state.is_shown(c))
        return [Comment(self, c.id) for c in shown]

    # The document as a whole

    @property
    def id(self):
        """The UUID of the document, or `None`. Other documents need it to refer to this one."""
        try:
            return UUID(self.root.get("binc.id"))
        except (ValueError, TypeError, AttributeError):
            return None

    def assign_id(self, *, new=False):
        """Return the UUID of the document, and give it one if it has none. A copy that is going to be a document of its own needs
        a new one."""
        if new or not self.id:
            self.root["binc.id"] = str(uuid4())
        return self.id

    @property
    def type(self):
        """The kind of the document, which is a URI, or `None`"""
        value = self.root.get("binc.type")
        return value if isinstance(value, str) else None

    @type.setter
    def type(self, uri):
        self.root["binc.type"] = uri

    # Sources

    @property
    def sources(self):
        """Other documents that this one refers to, by id"""
        return dict(self._state.sources)

    def add_source(self, document, name="", address=""):
        """Add another document by its `id`, or change the name and the address of one. Returns the number for `Reference`."""
        found = (i for i, s in self._state.sources.items() if s.document == document)
        id = next(found, None) or max(self._state.sources, default=0) + 1
        self.apply(ops.SetSource(id, document, name, address))
        return id

    def open_source(self, id, *, allow_outside=False):
        """Open a source for reading, or return `None` if its file is missing or is another document.

        This only opens files. One that is not in the folder of this document, or below it, needs `allow_outside=True`: ask the
        user before that."""
        source = self._state.sources[id]
        parts = urlsplit(source.address)
        if not source.address or parts.scheme not in ("", "file") or parts.netloc not in ("", "localhost"):
            return None
        path = unquote(parts.path)
        folder = os.path.dirname(self.path) if self.path else None
        if folder is None and not os.path.isabs(path):
            return None
        path = os.path.realpath(os.path.join(folder or "/", path))
        is_inside = folder is not None and os.path.commonpath([folder, path]) == folder
        if not is_inside and not allow_outside:
            raise PermissionError(f"{path} is outside of the folder of this document")
        try:
            other = Document.open(path, read_only=True, strict=False)
        except (OSError, NotBinc, NewerVersion):
            return None
        return other if other.id == source.document else None

    # Editing

    @contextmanager
    def transaction(self, message="", *, author="", time=None, id=None):
        """Changes that belong together. If there is an exception, none of them happens.

        `time` is a `datetime`, or milliseconds since 1970, such as `binc.now()`. Inside of another transaction, this one belongs to
        that, but can still fail alone."""
        self._check_writable()
        info = (id, timestamp(time), author, message)
        if self._edit:
            if any(info):
                raise ValueError("a transaction inside of another one has no message, author, time or id")
            edit = self._edit
            mark = edit.mark()
            try:
                yield self
            except BaseException:
                edit.roll_back(mark)
                raise
            return
        edit = self._edit = _Edit(self._state)
        mark = edit.mark()
        try:
            yield self
        except BaseException:
            edit.roll_back(mark)
            raise
        finally:
            self._edit = None
        if edit.encoded or any(info):
            self._undone.clear()
            self._commit(edit, info)

    def apply(self, operation):
        """Make an edit from an operation of `binc.operations`. Usually, `Node` has something easier."""
        if self._edit:
            self._edit.apply(operation)
        elif operation.number in _HISTORY or operation.number not in ops.READ:
            raise InvalidOperation("this operation can't be added as an edit")
        else:
            with self.transaction():
                self._edit.apply(operation)

    def _check_writable(self):
        if self.read_only:
            raise ReadOnly(f"the document can't be changed: {self.read_only}")

    def _commit(self, edit, info=(None, 0, "", "")):
        encoded = edit.encoded
        if any(info) or len(encoded) != 1:
            encoded = [ops.Transaction(len(encoded), *info).encode(), *encoded]
        self._append(b"".join(encoded), len(encoded), edit.log, edit.lasts)

    def _append(self, data, count, log=(), lasts=None):
        """Add a transaction, whose operations have been applied already"""
        self._logs.append((len(self._data), log, lasts or self._state.lasts()))
        self._revisions.append(self.revision + count)
        self._data += data
        self._ends.append(len(self._data))
        self._logged_until = len(self._data)

    # History

    @property
    def revision(self):
        """The number of operations in the file"""
        return self._revisions[-1] if self._revisions else 0

    def _start(self, index):
        """Where a transaction starts in the file"""
        return self._ends[index - 1] if index else len(HEADER)

    def history(self):
        """All transactions, snapshots and checkpoints, from the first one on"""
        revision = 0
        for index, (end, new) in enumerate(zip(self._ends, self._revisions)):
            yield Change(bytes(self._data[self._start(index) : end]), revision, new)
            revision = new

    def at(self, revision):
        """The document as it was at a revision, which is the `end` of a `Change`, only for reading"""
        index = bisect_right(self._revisions, revision)
        if revision != (self._revisions[index - 1] if index else 0):
            raise ValueError(f"revision {revision} is in the middle of a transaction, or doesn't exist")
        old = Document.from_bytes(self._data[: self._start(index)], strict=False)
        old.read_only = f"this is revision {revision} of another document"
        return old

    def add_snapshot(self, message="", *, author="", time=None):
        """Mark this version, so that it can be found again. Undo never removes it."""
        self._check_writable()
        if self._edit:
            raise InvalidOperation("a transaction can't have a snapshot")
        time = now() if time is None else timestamp(time)
        self._append(ops.Snapshot(uuid4(), time, author, message).encode(), 1)
        self._fixed = len(self._data)

    def add_checkpoint(self):
        """Add the hash of everything before it. `save` does this from time to time."""
        self._check_writable()
        if self._edit:
            raise InvalidOperation("a transaction can't have a checkpoint")
        position = len(self._data)
        self._append(ops.Checkpoint(self.hash).encode(), 1)
        self._checkpoints.append(position)

    def _piece(self):
        return self._checkpoints[-1] if self._checkpoints else 0

    @property
    def hash(self):
        """The hash of the document and its history, with 32 bytes"""
        if not self._hash or self._hash[0] != len(self._data):
            with memoryview(self._data) as data:
                self._hash = len(self._data), blake3(bytes(data[self._piece() :]))
        return self._hash[1]

    # Undo

    def _rebuild(self, position):
        """Compute the state at a position again, and remember how to go back a while from there"""
        data = bytes(self._data[:position])
        index = bisect_right(self._ends, position)
        first = max(0, index - 100)
        self._state = state = State()
        for number, r in _operations(data[: self._start(first)], len(HEADER)):
            ops.read_operation(number, r).apply(state)
        self._logs.clear()
        self._logged_until = self._start(first)
        for i in range(first, index):
            self._apply_again(i)

    def _apply_again(self, index, reverse=None):
        """Apply a transaction to the state, and add what reverses it to a list"""
        log, lasts, start = [], self._state.lasts(), self._start(index)
        for number, r in _operations(bytes(self._data[start : self._ends[index]])):
            operation = ops.read_operation(number, r)
            if reverse is not None and _is_change(number):
                reverse.append(operation.reverse(self._state))
            operation.apply(self._state, log)
        self._logs.append((start, log, lasts))
        self._logged_until = self._ends[index]

    def _go_back(self, position):
        """Change the state to the one at an earlier position"""
        while self._logged_until > position and self._logs:
            start, log, lasts = self._logs.pop()
            _take_back(self._state, log, lasts)
            self._logged_until = start
        if self._logged_until != position:
            self._rebuild(position)

    def _truncate(self, position):
        self._go_back(position)
        del self._data[position:]
        self._hash = None
        for positions in (self._ends, self._checkpoints):
            while positions and (positions[-1] > position or (positions is self._checkpoints and positions[-1] >= position)):
                positions.pop()
        del self._revisions[len(self._ends) :]
        self._same = {end: start for end, start in self._same.items() if end <= position}

    def _reverse(self, index):
        """Add edits that reverse a transaction. Everything after it has been reversed already. Returns whether there were any."""
        self._go_back(self._start(index))
        reverse = []
        self._apply_again(index, reverse)
        for i in range(index + 1, len(self._ends)):
            self._apply_again(i)
        edit = _Edit(self._state)
        for operations in reversed(reverse):
            for operation in operations:
                edit.apply(operation)
        if edit.encoded:
            self._commit(edit)
        return bool(edit.encoded)

    def _next_to_undo(self):
        """The index of the last transaction that changed something, and isn't undone"""
        position = len(self._data)
        while position > self._beginning:
            if position in self._same:
                position = self._same[position]
                continue
            index = bisect_right(self._ends, position) - 1
            start = self._start(index)
            if any(_is_change(number) for number, _ in _operations(bytes(self._data[start:position]))):
                return index
            position = start
        return None

    def _can_remove(self, position):
        return position >= self._fixed and not self.shared

    @property
    def can_undo(self):
        return not self.read_only and self._next_to_undo() is not None

    @property
    def can_redo(self):
        return not self.read_only and bool(self._undone)

    def undo(self):
        """Take the last transaction back. Returns whether there was one.

        It is removed from the history, unless a snapshot or something unknown comes after it. Then this adds edits that reverse it.
        The names of types, attributes and tags stay in that case, and sources, because nothing can remove them."""
        self._check_writable()
        if self._edit:
            raise InvalidOperation("the transaction isn't finished")
        while (index := self._next_to_undo()) is not None:
            start = self._start(index)
            if self._can_remove(start):
                data = bytes(self._data[start:])
                self._truncate(start)
                # The hash of a checkpoint may not match any more when this is added again
                parts, position = [], 0
                while position < len(data):
                    number, _, end = read_frame(data, position)
                    if number != ops.CHECKPOINT:
                        parts.append(data[position:end])
                    position = end
                self._undone.append((b"".join(parts), None))
                return True
            end = len(self._data)
            is_changed = self._reverse(index)
            self._same[len(self._data)] = start
            if is_changed:
                self._undone.append((None, end))
                return True
        return False

    def redo(self):
        """Take the last undo back. Returns whether there was one."""
        self._check_writable()
        if self._edit:
            raise InvalidOperation("the transaction isn't finished")
        if not self._undone:
            return False
        data, reversed_at = self._undone.pop()
        if data is not None:
            position = len(self._data)
            self._data += data
            self._index_again(position)
            for index in range(bisect_right(self._ends, position), len(self._ends)):
                self._apply_again(index)
        elif self._can_remove(reversed_at):
            self._truncate(reversed_at)
        else:
            self._reverse(bisect_right(self._ends, reversed_at))
        return True

    def _index_again(self, position):
        """Find the transactions from a position on"""
        revision, missing = self.revision, 0
        for number, r in _operations(bytes(self._data[position:])):
            revision += 1
            if missing:
                missing -= 1
            elif number == ops.TRANSACTION:
                missing = r.varint()
            if not missing:
                self._ends.append(position + r.end)
                self._revisions.append(revision)

    # Compaction

    def compact(self, revision=None, *, before=None):
        """A copy of the document without the history before a revision, or before a time, or without any history. Returns `None` if
        there is nothing to remove.

        Everything that is in the document stays, with the same ids. What was removed from it earlier is gone for good."""
        from .compaction import compact

        return compact(self, revision, before)

    def reference(self, node, source=0):
        """A `Reference` to a node of this document, or of a source that was opened"""
        return Reference(node.id, source, node.name)

    def __repr__(self):
        where = f" {self.path}" if self.path else ""
        return f"<Document{where}: {len(self._state.nodes) - 1} nodes, revision {self.revision}>"
