"""All operations of binc v1.1, and those for texts of v1.2: how they are written, what they change, and what reverses them.

`apply` either changes the state, or raises `InvalidOperation` and leaves it as it was."""

from uuid import UUID

from .arrays import Array, kind_number, read_kind
from .encoding import FIRST_ALIAS, Reader, frame, sized, string, varint
from .errors import InvalidOperation
from .packing import BLOCK
from .state import NO_UNIT, CommentData, NodeData, Source
from .texts import Text, encode_runs_as_edits, format_bytes, read_format
from .values import READERS, Reference, encode_value

TRANSACTION, CHECKPOINT, SNAPSHOT = 160, 161, 162


def _write_id(value):
    if not 0 <= value < FIRST_ALIAS:
        raise InvalidOperation(f"{value} is not an id")
    return varint(value)


def _check_characters(data):
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        raise InvalidOperation("the new characters are not valid UTF-8") from None
    return data


def _read_optional_uuid(r):
    data = r.data_bytes()
    if len(data) not in (0, 16):
        raise InvalidOperation("the id doesn't have 16 bytes")
    return UUID(bytes=bytes(data)) if data else None


# How each kind of field is read and written
_READ = {
    "id": Reader.id,
    "varint": Reader.varint,
    "field": Reader.field,
    "string": Reader.string,
    "characters": lambda r: _check_characters(r.data_bytes()),
    "flag": Reader.flag,
    "uuid": lambda r: UUID(bytes=bytes(r.bytes(16))),
    "optional": _read_optional_uuid,
    "hash": lambda r: bytes(r.bytes(32)),
    "digits": lambda r: r.byte() if r.rest else 0,
}
_WRITE = {
    "id": _write_id,
    "varint": varint,
    "field": varint,
    "string": string,
    "characters": lambda v: sized(_check_characters(v)),
    "flag": lambda v: b"\1" if v else b"\0",
    "uuid": lambda v: v.bytes,
    "optional": lambda v: sized(v.bytes if v else b""),
    "hash": bytes,
    "digits": lambda v: bytes([v]) if v else b"",
}


class Operation:
    """The class of all operations. `number` is the id in files."""

    __slots__ = ()
    number = None
    fields = ()

    def __init__(self, *values):
        for (name, _), value in zip(self.fields, values, strict=True):
            setattr(self, name, value)

    @classmethod
    def read(cls, r):
        self = cls.__new__(cls)
        for name, kind in cls.fields:
            setattr(self, name, _READ[kind](r))
        return self

    def content(self):
        return b"".join(_WRITE[kind](getattr(self, name)) for name, kind in self.fields)

    def encode(self):
        return frame(self.number, self.content())

    def apply(self, state, log=None):
        """Operations about the history change nothing"""

    def reverse(self, state):
        """Operations that lead back to `state`, which is the one before this operation. Names of types, attributes and tags stay
        defined, and sources stay, because no operation removes them."""
        return []

    def __repr__(self):
        names = [n for n in self.__slots__] or [n for n, _ in self.fields]
        return f"{type(self).__name__}({', '.join(f'{n}={getattr(self, n)!r}' for n in names)})"


def _operation(number, **fields):
    """The base class of an operation with these fields"""
    members = {"__slots__": tuple(fields), "number": number, "fields": tuple(fields.items())}
    return type("Fields", (Operation,), members)


class AddNode(_operation(1, id="id", type="id", parent="id", index="varint")):
    @classmethod
    def read(cls, r):
        self = cls.__new__(cls)
        self.id, self.type, self.parent, self.index = r.id(), r.id(), r.id(), r.varint()
        return self

    def apply(self, state, log=None):
        id, nodes = self.id, state.nodes
        parent = nodes.get(self.parent)
        if parent is None:
            raise InvalidOperation(f"node {self.parent} doesn't exist")
        if id in nodes:
            raise InvalidOperation(f"node {id} exists already")
        siblings = parent.children
        if self.index > len(siblings):
            raise InvalidOperation("the index is larger than the number of children")
        siblings.insert(self.index, id)
        nodes[id] = NodeData(self.parent, self.type)
        if id > state.last_node:
            state.last_node = id
        if self.type > state.types.last:
            state.types.last = self.type
        if log is not None:
            index = self.index

            def take_back():
                del siblings[index]
                del nodes[id]

            log.append(take_back)

    def reverse(self, state):
        return [RemoveNode(self.id)]


class RemoveNode(_operation(2, id="id")):
    def apply(self, state, log=None):
        node = state.node(self.id)
        if self.id == 0:
            raise InvalidOperation("the root node can't be removed")
        siblings = state.nodes[node.parent].children
        index = siblings.index(self.id)
        removed = {id: state.nodes[id] for id in state.walk(self.id)}
        del siblings[index]
        for id in removed:
            del state.nodes[id]
        if log is not None:
            log.append(lambda: (siblings.insert(index, self.id), state.nodes.update(removed)))

    def reverse(self, state):
        return add_operations(state, self.id)


class MoveNode(_operation(3, id="id", parent="id", index="varint")):
    def apply(self, state, log=None):
        node, parent = state.node(self.id), state.node(self.parent)
        if self.id == 0:
            raise InvalidOperation("the root node can't be moved")
        ancestor = self.parent
        while ancestor is not None:
            if ancestor == self.id:
                raise InvalidOperation("a node can't be moved into itself")
            ancestor = state.nodes[ancestor].parent
        old = state.nodes[node.parent]
        if self.index > len(parent.children) - (parent is old):
            raise InvalidOperation("the index is larger than the number of children")
        index, old_parent = old.children.index(self.id), node.parent
        del old.children[index]
        parent.children.insert(self.index, self.id)
        node.parent = self.parent
        if log is not None:

            def take_back():
                del parent.children[self.index]
                old.children.insert(index, self.id)
                node.parent = old_parent

            log.append(take_back)

    def reverse(self, state):
        node = state.nodes[self.id]
        return [MoveNode(self.id, node.parent, state.nodes[node.parent].children.index(self.id))]


class SetType(_operation(4, node="id", type="id")):
    def apply(self, state, log=None):
        node = state.node(self.node)
        old = node.type
        node.type = self.type
        if self.type > state.types.last:
            state.types.last = self.type
        if log is not None:
            log.append(lambda: setattr(node, "type", old))

    def reverse(self, state):
        return [SetType(self.node, state.nodes[self.node].type)]


class DefineTypeName(_operation(5, id="id", name="string")):
    def apply(self, state, log=None):
        if self.id == 0:
            raise InvalidOperation("the type 0 can't have a name")
        state.types.define(self.id, self.name, log)


class SetName(_operation(6, node="id", name="string")):
    def apply(self, state, log=None):
        node = state.node(self.node)
        old = node.name
        node.name = self.name
        if log is not None:
            log.append(lambda: setattr(node, "name", old))

    def reverse(self, state):
        return [SetName(self.node, state.nodes[self.node].name)]


class DefineAttributeName(_operation(7, id="id", name="string")):
    def apply(self, state, log=None):
        state.attributes.define(self.id, self.name, log)


def _check_reference(state, source):
    if source and source not in state.sources:
        raise InvalidOperation(f"source {source} doesn't exist")


def _check_formats(state, formats):
    """Formats can be references, and they use ids of attributes as well"""
    for attribute, number, value in formats:
        if number == Reference.number:
            _check_reference(state, Reader(value).id())
        state.attributes.last = max(state.attributes.last, attribute)


class SetAttribute(Operation):
    """Sets a value of any type. The number of the operation is the one of that type."""

    __slots__ = ("node", "attribute", "value")

    def __init__(self, node, attribute, value):
        self.node = node
        self.attribute = attribute
        self.value = value

    @property
    def number(self):
        return encode_value(self.value)[0]

    def encode(self):
        number, value = encode_value(self.value)
        return frame(number, _write_id(self.node) + _write_id(self.attribute) + value)

    def content(self):
        return _write_id(self.node) + _write_id(self.attribute) + encode_value(self.value)[1]

    def apply(self, state, log=None):
        node, attribute, value = state.nodes.get(self.node), self.attribute, self.value
        if node is None:
            raise InvalidOperation(f"node {self.node} doesn't exist")
        if type(value) is Reference:
            _check_reference(state, value.source)
        elif type(value) is Text:
            for source in value.sources:
                _check_reference(state, source)
            _check_formats(state, value.formats_used())
            if value.last_format > state.attributes.last:
                state.attributes.last = value.last_format
        if attribute > state.attributes.last:
            state.attributes.last = attribute
        if log is None:
            node.attributes[attribute] = value
        else:
            state.set_attribute(node, attribute, value, log)

    def reverse(self, state):
        node = state.nodes[self.node]
        if self.attribute not in node.attributes:
            return [RemoveAttribute(self.node, self.attribute)]
        return _attribute_operations(self.node, node, self.attribute)


def _reader(read_value):
    def read(r):
        return SetAttribute(r.id(), r.id(), read_value(r))

    return read


class RemoveAttribute(_operation(10, node="id", attribute="id")):
    def apply(self, state, log=None):
        attributes = state.node(self.node).attributes
        state.attributes.last = max(state.attributes.last, self.attribute)
        if self.attribute in attributes:
            old = attributes.pop(self.attribute)
            if log is not None:
                log.append(lambda: attributes.__setitem__(self.attribute, old))
            node = state.nodes[self.node]
            if node.units and self.attribute in node.units:
                state.set_unit(node, self.attribute, NO_UNIT, log)

    def reverse(self, state):
        node = state.nodes[self.node]
        if self.attribute not in node.attributes:
            return []
        return _attribute_operations(self.node, node, self.attribute)


class SetUnit(_operation(167, node="id", attribute="id", unit="string", digits="digits")):
    """Sets what the value of an attribute is measured in, such as `kg`, and how many digits of whole numbers are behind the
    point. An empty unit without digits is none."""

    def __init__(self, node, attribute, unit, digits=0):
        super().__init__(node, attribute, unit, digits)

    def apply(self, state, log=None):
        node = state.node(self.node)
        state.attributes.last = max(state.attributes.last, self.attribute)
        # Somebody else may have removed the attribute at the same time
        if self.attribute in node.attributes:
            state.set_unit(node, self.attribute, (self.unit, self.digits), log)

    def reverse(self, state):
        node = state.nodes[self.node]
        if self.attribute not in node.attributes:
            return []
        return [SetUnit(self.node, self.attribute, *(node.units or {}).get(self.attribute, NO_UNIT))]


class DefineTagName(_operation(20, id="id", name="string")):
    def apply(self, state, log=None):
        state.tags.define(self.id, self.name, log)


class _ChangeTag(Operation):
    __slots__ = ()

    def apply(self, state, log=None):
        node = state.node(self.node)
        old = node.tags
        node.tags = old | {self.tag} if self.is_set else old - {self.tag}
        state.tags.last = max(state.tags.last, self.tag)
        if log is not None:
            log.append(lambda: setattr(node, "tags", old))

    def reverse(self, state):
        if (self.tag in state.nodes[self.node].tags) == self.is_set:
            return []
        return [RemoveTag(self.node, self.tag) if self.is_set else SetTag(self.node, self.tag)]


class SetTag(_ChangeTag, _operation(24, node="id", tag="id")):
    is_set = True


class RemoveTag(_ChangeTag, _operation(25, node="id", tag="id")):
    is_set = False


class SetSource(_operation(33, id="id", document="uuid", name="string", address="string")):
    def apply(self, state, log=None):
        sources, id = state.sources, self.id
        if id == 0:
            raise InvalidOperation("0 is this document, and not a source")
        if any((i == id) != (s.document == self.document) for i, s in sources.items()):
            raise InvalidOperation("a source is always the same document, and no other source is")
        old = sources.get(id)
        sources[id] = Source(id, self.document, self.name, self.address)
        if log is not None:
            log.append(lambda: sources.pop(id) if old is None else sources.__setitem__(id, old))

    def reverse(self, state):
        old = state.sources.get(self.id)
        return [SetSource(old.id, old.document, old.name, old.address)] if old else []


def _array(state, id, attribute, kind):
    array = state.node(id).attributes.get(attribute)
    if type(array) is not Array:
        raise InvalidOperation("the attribute is not an array")
    if array.kind != kind:
        raise InvalidOperation("the array has elements of another type")
    return array


class UpdateArray(Operation):
    """Replaces the elements in a range, which begins at `start` and has the shape of the array `part`"""

    __slots__ = ("node", "attribute", "start", "part")
    number = 83

    def __init__(self, node, attribute, start, part):
        self.node, self.attribute, self.start, self.part = node, attribute, tuple(start), part
        if len(self.start) != len(part.shape):
            raise InvalidOperation("the start and the new elements have another number of dimensions")

    @classmethod
    def read(cls, r):
        node, attribute, kind, count = r.id(), r.id(), read_kind(r), r.varint()
        if not 1 <= count <= 8:
            raise InvalidOperation("an array has 1 to 8 dimensions")
        ranges = [(r.varint(), r.varint()) for _ in range(count)]
        part = Array.unpack(kind, [size for _, size in ranges], r.varint(), r.data_bytes())
        return cls(node, attribute, [start for start, _ in ranges], part)

    def content(self):
        part = self.part
        head = _write_id(self.node) + _write_id(self.attribute) + varint(kind_number(part.kind))
        ranges = b"".join(varint(a) + varint(size) for a, size in zip(self.start, part.shape))
        return head + varint(len(part.shape)) + ranges + part.pack()

    def apply(self, state, log=None):
        array = _array(state, self.node, self.attribute, self.part.kind)
        state.set_attribute(state.nodes[self.node], self.attribute, array.updated(self.start, self.part), log)

    def reverse(self, state):
        array = state.nodes[self.node].attributes[self.attribute]
        return [UpdateArray(self.node, self.attribute, self.start, array.part(self.start, self.part.shape))]


class SpliceArray(Operation):
    """Removes and inserts elements along an axis. `part` is an array with the new ones, or the compression and the bytes in the
    file, since the size of the elements depends on the array."""

    __slots__ = ("node", "attribute", "kind", "axis", "start", "remove", "insert", "part")
    number = 84

    def __init__(self, node, attribute, kind, axis, start, remove, insert, part):
        self.node, self.attribute, self.kind, self.axis = node, attribute, kind, axis
        self.start, self.remove, self.insert, self.part = start, remove, insert, part

    @classmethod
    def read(cls, r):
        values = r.id(), r.id(), read_kind(r), r.varint(), r.varint(), r.varint(), r.varint()
        return cls(*values, (r.varint(), r.data_bytes()))

    def content(self):
        numbers = kind_number(self.kind), self.axis, self.start, self.remove, self.insert
        part = varint(self.part[0]) + sized(self.part[1]) if isinstance(self.part, tuple) else self.part.pack()
        return _write_id(self.node) + _write_id(self.attribute) + b"".join(map(varint, numbers)) + part

    def apply(self, state, log=None):
        array, part = _array(state, self.node, self.attribute, self.kind), self.part
        if isinstance(part, tuple):
            part = Array.unpack(self.kind, array.insert_shape(self.axis, self.insert), *part)
        new = array.spliced(self.axis, self.start, self.remove, part)
        state.set_attribute(state.nodes[self.node], self.attribute, new, log)

    def reverse(self, state):
        array = state.nodes[self.node].attributes[self.attribute]
        start = [0] * len(array.shape)
        start[self.axis] = self.start
        old = array.part(start, array.insert_shape(self.axis, self.remove))
        values = self.kind, self.axis, self.start, self.insert, self.remove, old
        return [SpliceArray(self.node, self.attribute, *values)]


class SpliceText(
    _operation(88, node="id", field="field", inherit="varint", start="varint", remove="varint", insert="characters")
):
    """Removes and inserts characters. `field` is 0 for the name of the node, and otherwise the id of an attribute + 1.
    Positions are bytes of UTF-8, and so is `insert`."""

    def apply(self, state, log=None):
        if self.inherit > 2:
            raise InvalidOperation("there is no such way to inherit formats")
        node = state.node(self.node)
        text, has_formats = state.text(node, self.field)
        new = text.spliced(self.start, self.remove, bytes(self.insert), self.inherit)
        state.set_text(node, self.field, new, has_formats, log)

    def reverse(self, state):
        text, _ = state.text(state.nodes[self.node], self.field)
        old, at = text.part(self.start, self.remove), (self.node, self.field)
        result = [SpliceText(*at, 0, self.start, len(self.insert), old.data)]
        for start, length, attribute, value in encode_runs_as_edits(old):
            result.append(FormatText(*at, self.start + start, length, attribute, value))
        return result


class FormatText(Operation):
    """Changes one format in a range of a text. `value` is its type and the encoded value, or `None` to remove the format."""

    __slots__ = ("node", "field", "start", "length", "attribute", "value")
    number = 89

    def __init__(self, node, field, start, length, attribute, value):
        self.node, self.field, self.start, self.length = node, field, start, length
        self.attribute, self.value = attribute, value

    @classmethod
    def read(cls, r):
        values = r.id(), r.varint(), r.varint(), r.varint(), r.id()
        number = r.varint()
        return cls(*values, read_format(number, r) if number else None)

    def content(self):
        numbers = varint(self.field) + varint(self.start) + varint(self.length)
        return _write_id(self.node) + numbers + _write_id(self.attribute) + format_bytes(self.value)

    def apply(self, state, log=None):
        node = state.node(self.node)
        text, has_formats = state.text(node, self.field)
        if not has_formats:
            raise InvalidOperation("a string has no formats")
        new = text.formatted(self.start, self.length, self.attribute, self.value)
        _check_formats(state, [(self.attribute, *self.value)] if self.value else [(self.attribute, 0, b"")])
        state.set_text(node, self.field, new, True, log)

    def reverse(self, state):
        text, _ = state.text(state.nodes[self.node], self.field)
        result, start = [], self.start
        for length, formats in text.part(self.start, self.length).runs:
            old = next((tuple(f[1:]) for f in formats if f[0] == self.attribute), None)
            if old != self.value:
                last = result[-1] if result else None
                if last and last.value == old and last.start + last.length == start:
                    last.length += length
                else:
                    result.append(FormatText(self.node, self.field, start, length, self.attribute, old))
            start += length
        return result


class MoveText(
    _operation(
        90, node="id", field="field", start="varint", length="varint", to_node="id", to_field="field", at="varint"
    )
):
    """Moves a range of a text to another one, with its formats. If the other attribute doesn't exist, it is made."""

    def apply(self, state, log=None):
        if (self.node, self.field) == (self.to_node, self.to_field):
            raise InvalidOperation("a part of a text can't be moved within it")
        node, to_node = state.node(self.node), state.node(self.to_node)
        text, has_formats = state.text(node, self.field)
        moved = text.part(self.start, self.length)
        if self._is_new(to_node):
            target, target_has_formats = Text(), has_formats
        else:
            target, target_has_formats = state.text(to_node, self.to_field)
        if has_formats != target_has_formats:
            raise InvalidOperation("one is a text, and the other one a string")
        target = target.replaced(self.at, 0, moved)
        state.set_text(node, self.field, text.replaced(self.start, self.length, Text()), has_formats, log)
        state.set_text(to_node, self.to_field, target, has_formats, log)
        state.attributes.last = max(state.attributes.last, self.to_field - 1)

    def _is_new(self, to_node):
        return self.to_field > 0 and self.to_field - 1 not in to_node.attributes

    def reverse(self, state):
        result = [
            MoveText(self.to_node, self.to_field, self.at, self.length, self.node, self.field, self.start),
        ]
        if self._is_new(state.nodes[self.to_node]):
            result.append(RemoveAttribute(self.to_node, self.to_field - 1))
        return result


class Transaction(
    _operation(TRANSACTION, count="varint", id="optional", time="varint", author="string", message="string")
):
    """Starts a transaction with the next `count` operations"""


class Checkpoint(_operation(CHECKPOINT, hash="hash")):
    """Has the hash of everything before it"""


class Snapshot(_operation(SNAPSHOT, id="optional", time="varint", author="string", message="string")):
    """Marks a version that somebody may want to come back to"""


class AddComment(
    _operation(163, id="id", node="id", parent="id", time="varint", author="string", text="string")
):
    def apply(self, state, log=None):
        comments, id = state.comments, self.id
        if id == 0 or id in comments:
            raise InvalidOperation("this is not the id of a new comment")
        state.node(self.node)
        if self.parent:
            parent = comments.get(self.parent)
            if parent is None or self.parent > id or parent.node != self.node:
                raise InvalidOperation("a comment can only answer an earlier one on the same node")
        comments[id] = CommentData(id, self.node, self.parent, self.time, self.author, self.text)
        if log is not None:
            log.append(lambda: comments.pop(id))

    def reverse(self, state):
        return [RemoveComment(self.id, True)]


class SetCommentText(_operation(164, id="id", time="varint", text="string")):
    def apply(self, state, log=None):
        comment = state.comment(self.id)
        old = comment.edited, comment.text
        comment.edited, comment.text = self.time, self.text
        if log is not None:
            log.append(lambda: (setattr(comment, "edited", old[0]), setattr(comment, "text", old[1])))

    def reverse(self, state):
        comment = state.comments[self.id]
        return [SetCommentText(self.id, comment.edited, comment.text)]


class ResolveComment(_operation(165, id="id", resolved="flag")):
    def apply(self, state, log=None):
        comment = state.comment(self.id)
        old, comment.resolved = comment.resolved, self.resolved
        if log is not None:
            log.append(lambda: setattr(comment, "resolved", old))

    def reverse(self, state):
        old = state.comments[self.id].resolved
        return [] if old == self.resolved else [ResolveComment(self.id, old)]


class RemoveComment(_operation(166, id="id", removed="flag")):
    def apply(self, state, log=None):
        comment = state.comment(self.id)
        old, comment.removed = comment.removed, self.removed
        if log is not None:
            log.append(lambda: setattr(comment, "removed", old))

    def reverse(self, state):
        old = state.comments[self.id].removed
        return [] if old == self.removed else [RemoveComment(self.id, old)]


class UnknownOperation(Operation):
    """An operation of a later version, which is kept"""

    __slots__ = ("number", "data")

    def __init__(self, number, data):
        self.number, self.data = number, data

    @property
    def may_change_nodes(self):
        return not 160 <= self.number <= 191

    def content(self):
        return self.data


_KNOWN = (AddNode, RemoveNode, MoveNode, SetType, DefineTypeName, SetName, DefineAttributeName, RemoveAttribute)
_KNOWN += (DefineTagName, SetTag, RemoveTag, SetSource, UpdateArray, SpliceArray, SpliceText, FormatText, MoveText)
_KNOWN += (Transaction, Checkpoint, Snapshot, AddComment, SetCommentText, ResolveComment, RemoveComment, SetUnit)
READ = {number: _reader(read) for number, read in READERS.items()} | {o.number: o.read for o in _KNOWN}


def read_operation(number, r):
    """Read the content of an operation. What is left in the reader afterwards are fields of a later version."""
    read = READ.get(number)
    return read(r) if read else UnknownOperation(number, bytes(r.bytes(r.rest)))


def set_operations(node, attribute, value):
    """Set an attribute. A large array becomes several operations."""
    if type(value) is Array and value.size > BLOCK:
        result = [SetAttribute(node, attribute, Array(value.kind, value.shape))]
        for start, shape in value.ranges():
            result.append(UpdateArray(node, attribute, start, value.part(start, shape)))
        return result
    return [SetAttribute(node, attribute, value)]


def _attribute_operations(id, node, attribute):
    """Set an attribute as it is on a node, with its unit"""
    result = set_operations(id, attribute, node.attributes[attribute])
    if node.units and attribute in node.units:
        result.append(SetUnit(id, attribute, *node.units[attribute]))
    return result


def content_operations(state, id):
    """Everything on a node, except for its type and its children"""
    node = state.nodes[id]
    result = [SetName(id, node.name)] if node.name else []
    for attribute in sorted(node.attributes):
        result += _attribute_operations(id, node, attribute)
    return result + [SetTag(id, tag) for tag in sorted(node.tags)]


def add_operations(state, id):
    """Add a node again, with everything below it"""
    nodes, result = state.nodes, []
    # Not recursive, because the tree can be deeper than the stack
    to_do = [(nodes[nodes[id].parent].children.index(id), id)]
    while to_do:
        index, id = to_do.pop()
        node = nodes[id]
        result.append(AddNode(id, node.type, node.parent, index))
        result += content_operations(state, id)
        to_do += reversed(list(enumerate(node.children)))
    return result


__all__ = [o.__name__ for o in _KNOWN] + ["Operation", "SetAttribute", "UnknownOperation"]
