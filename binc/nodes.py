"""Nodes and comments as applications see them. They only know their id, so they always show how the document is now."""

from decimal import Context, Decimal

from . import operations as ops
from .arrays import Array
from .errors import InvalidOperation
from .numbers import Integer
from .state import NO_UNIT
from .texts import Text, byte_range, encode_format
from .times import now, timestamp
from .values import Reference, convert

NAME = None
"""Use this instead of an attribute to edit the name of a node with `splice_text` and `move_text`"""

_INHERIT = {None: 0, "before": 1, "after": 2}

# The one of the program could round
_EXACT = Context(prec=400, Emin=-10**6, Emax=10**6)


def _without_point(value, digits):
    """A number as a whole one, and how many digits are behind the point, which are at least as many as before"""
    number = Decimal(value)
    if not number.is_finite():
        raise InvalidOperation(f"{number} is not a number that can be stored exactly")
    if not number:
        return type(value)(0) if isinstance(value, Integer) else 0, max(digits, -number.as_tuple().exponent)
    digits = max(digits, -number.as_tuple().exponent)
    if digits > 255 or number.adjusted() > 20:
        raise InvalidOperation(f"{number} is too large for 64 bits")
    whole = int(number.scaleb(digits, _EXACT))
    if isinstance(value, Integer):
        low, high = value.limits()
        if not low <= whole <= high:
            raise InvalidOperation(f"{number} is too large for {value.kind} with {digits} digits behind the point")
        return type(value)(whole), digits
    return whole, digits


class Node:
    """A node of a document.

    Attributes are like the entries of a dictionary: `node["done"] = True`, `node.get("done", False)`, `del node["done"]`. Their
    keys are names, or the id of an attribute that has no name. The values can be `str`, `bool`, `int`, `float`, `bytes`,
    `decimal.Decimal`, `uuid.UUID`, `datetime`, `date`, `timedelta`, another `Node`, and the types of this package. What is read is of those types: an
    `int` comes back as `I64`, a `date` as `Time`, and a node as `Reference`.

    A `Decimal` is exact, such as an amount of money. It is stored as a whole number, and the unit says how many digits are behind
    the point, see `digits`. From then on, every number for this attribute has at least as many."""

    __slots__ = ("document", "id")

    def __init__(self, document, id):
        self.document = document
        self.id = id

    @property
    def _node(self):
        return self.document._state.node(self.id)

    @property
    def exists(self):
        """Whether the node is still in the document"""
        return self.id in self.document._state.nodes

    # The tree

    @property
    def parent(self):
        """The node above this one, or `None` for the root"""
        parent = self._node.parent
        return None if parent is None else Node(self.document, parent)

    @property
    def children(self):
        return [Node(self.document, id) for id in self._node.children]

    @property
    def index(self):
        """The position among the children of the parent"""
        return self.document._state.nodes[self._node.parent].children.index(self.id) if self.id else 0

    def walk(self):
        """This node and everything below it, in the order in which it is shown"""
        for id in list(self.document._state.walk(self._node and self.id)):
            yield Node(self.document, id)

    def add(self, type=None, *, name="", index=None, attributes=None, tags=()):
        """Add a node below this one, at the end or at an index"""
        document = self.document
        with document.transaction():
            type_id = document._name_id("types", type) if type else 0
            id = document._state.last_node + 1
            index = len(self._node.children) if index is None else index
            document.apply(ops.AddNode(id, type_id, self.id, index))
            node = Node(document, id)
            if name:
                node.name = name
            for key, value in (attributes or {}).items():
                node[key] = value
            for tag in tags:
                node.add_tag(tag)
        return node

    def move(self, parent, index=None):
        """Move this node to another place, at the end or at an index, which is the final position"""
        if index is None:
            index = len(parent._node.children) - (self._node.parent == parent.id)
        self.document.apply(ops.MoveNode(self.id, parent.id, index))

    def remove(self):
        """Remove this node with everything below it"""
        self.document.apply(ops.RemoveNode(self.id))

    # Type, name and tags

    @property
    def type(self):
        """The name of the type, or its id if it has no name, or `None`"""
        id = self._node.type
        return self.document._state.types.by_id.get(id, id or None)

    @type.setter
    def type(self, type):
        with self.document.transaction():
            type_id = self.document._name_id("types", type) if type else 0
            self.document.apply(ops.SetType(self.id, type_id))

    @property
    def name(self):
        return self._node.name

    @name.setter
    def name(self, name):
        self.document.apply(ops.SetName(self.id, name))

    @property
    def tags(self):
        """The names of the tags, or the ids of those without a name"""
        names = self.document._state.tags.by_id
        return frozenset(names.get(tag, tag) for tag in self._node.tags)

    def add_tag(self, tag):
        with self.document.transaction():
            self.document.apply(ops.SetTag(self.id, self.document._name_id("tags", tag)))

    def remove_tag(self, tag):
        if tag in self.tags:
            self.document.apply(ops.RemoveTag(self.id, self.document._name_id("tags", tag)))

    # Attributes

    def _find(self, attribute):
        """The id of an attribute, or `None` if nobody has used the name"""
        return attribute if isinstance(attribute, int) else self.document._state.attributes.by_name.get(attribute)

    def __getitem__(self, attribute):
        id = self._find(attribute)
        try:
            return self._with_point(id, self._node.attributes[id])
        except KeyError:
            raise KeyError(attribute) from None

    def _unit(self, id):
        return (self._node.units or {}).get(id, NO_UNIT)

    def _with_point(self, id, value):
        digits = self._unit(id)[1]
        return Decimal(value).scaleb(-digits, _EXACT) if digits and isinstance(value, Integer) else value

    def __setitem__(self, attribute, value):
        self._set(attribute, value)

    def _set(self, attribute, value, unit=None):
        if isinstance(value, Node):
            if value.document is not self.document:
                raise ValueError("this is a node of another document. Add that as a source, and use `Reference`.")
            value = Reference(value.id, name=value.name)
        document = self.document
        with document.transaction():
            id = document._name_id("attributes", attribute)
            code, digits = self._unit(id)
            had_digits = digits > 0
            old = self._node.attributes.get(id)
            if isinstance(value, Decimal) or digits and isinstance(value, int) and not isinstance(value, bool):
                value, digits = _without_point(value, digits)
            elif not isinstance(value, Array):
                digits = 0
            document.apply(ops.SetAttribute(self.id, id, convert(value, old)))
            # Both are always written together, or somebody else who changes them at once could move the point
            if unit is not None or digits or had_digits:
                document.apply(ops.SetUnit(self.id, id, code if unit is None else unit, digits))

    def __delitem__(self, attribute):
        self[attribute]  # Fails if it doesn't exist
        self.document.apply(ops.RemoveAttribute(self.id, self._find(attribute)))

    def __contains__(self, attribute):
        return self._find(attribute) in self._node.attributes

    __iter__ = None  # Otherwise, Python would try the attributes 0, 1, 2 …

    def get(self, attribute, default=None):
        id = self._find(attribute)
        attributes = self._node.attributes
        return self._with_point(id, attributes[id]) if id in attributes else default

    def stored(self, attribute):
        """The value as it is in the file: 1999 and not `Decimal("19.99")` if two digits are behind the point"""
        self[attribute]  # Fails if it doesn't exist
        return self._node.attributes[self._find(attribute)]

    @property
    def attributes(self):
        """All attributes in a dictionary. Changing it changes nothing in the document."""
        names = self.document._state.attributes.by_id
        attributes = sorted(self._node.attributes.items(), key=lambda a: a[0])
        return {names.get(id, id): self._with_point(id, value) for id, value in attributes}

    def unit(self, attribute):
        """What a number or an array is measured in, such as `kg`, or `None`"""
        return self._unit(self._find(attribute))[0] or None

    def digits(self, attribute):
        """How many digits of a whole number, or of those in an array, are behind the point. They are already in the `Decimal` that
        `node[attribute]` returns, but not in the elements of an array."""
        return self._unit(self._find(attribute))[1]

    def set(self, attribute, value, unit):
        """Set an attribute with its unit: a code of UCUM, such as `kg` or `Cel` for °C, or of a currency, such as `EUR`.

        `node[attribute] = value` keeps the unit. If others edit the document at the same time, use this instead, so that nobody
        gets your number with their unit."""
        self._set(attribute, value, unit or "")

    def set_unit(self, attribute, unit, digits=None):
        """Set only the unit of an attribute, such as an array. `None` removes it.

        `digits` is how many digits of whole numbers are behind the point, and `None` leaves that as it is. Nothing is converted, so
        other digits change what the numbers mean."""
        self[attribute]  # Fails if it doesn't exist
        id = self._find(attribute)
        digits = self._unit(id)[1] if digits is None else digits
        if not 0 <= digits <= 255:
            raise InvalidOperation(f"{digits} is not a number of digits from 0 to 255")
        self.document.apply(ops.SetUnit(self.id, id, unit or "", digits))

    # Texts

    def _field(self, attribute):
        if attribute is NAME:
            return 0
        id = self._find(attribute)
        if id is None:
            raise InvalidOperation(f"no node has an attribute {attribute!r}")
        return id + 1

    def _characters(self, field):
        return self.document._state.text(self._node, field)[0].string

    def splice_text(self, attribute, start, remove, insert="", *, formats="before"):
        """Remove characters from a text or a string, and insert others there. Positions count characters, as in Python.

        The new ones have the formats of the character `before`, of the one `after`, or none with `formats=None`."""
        field = self._field(attribute)
        start, remove = byte_range(self._characters(field), start, remove)
        inherit = _INHERIT[formats]
        self.document.apply(ops.SpliceText(self.id, field, inherit, start, remove, insert.encode("utf-8")))

    def format_text(self, attribute, start, length, format, value=True):
        """Set a format of characters in a text, such as `strong`, or remove it with the value `None`"""
        with self.document.transaction():
            id = self.document._name_id("attributes", format)
            field = self._field(attribute)
            start, length = byte_range(self._characters(field), start, length)
            value = None if value is None else encode_format(convert(value))
            self.document.apply(ops.FormatText(self.id, field, start, length, id, value))

    def move_text(self, attribute, start, length, to, to_attribute, at=0):
        """Move characters with their formats to a text of another node. If it has no such attribute, it gets one.

        So a paragraph is split with a new node and all that is behind the cursor, and joined with the one before by moving all of
        it to its end, and then removing the node."""
        with self.document.transaction():
            field = self._field(attribute)
            start, length = byte_range(self._characters(field), start, length)
            to_field = 0
            if to_attribute is not NAME:
                to_field = self.document._name_id("attributes", to_attribute) + 1
            if to_field == 0 or to_field - 1 in to._node.attributes:
                at, _ = byte_range(to._characters(to_field), at, 0)
            self.document.apply(ops.MoveText(self.id, field, start, length, to.id, to_field, at))

    def spans(self, attribute):
        """The characters of a text in ranges with the same formats: `[("We ", {}), ("go", {"strong": True})]`"""
        value = self[attribute]
        text = value if isinstance(value, Text) else Text(value)
        names = self.document._state.attributes.by_id
        return [(string, {names.get(id, id): v for id, v in formats.items()}) for string, formats in text.spans()]

    def set_spans(self, attribute, spans):
        """Set a text from what `spans` returns"""
        document = self.document
        with document.transaction():
            data, runs = [], []
            for string, formats in spans:
                data.append(string.encode("utf-8"))
                ids = ((document._name_id("attributes", name), value) for name, value in formats.items())
                encoded = tuple(sorted((id, *encode_format(convert(value))) for id, value in ids))
                runs.append((len(data[-1]), encoded))
            self[attribute] = Text(b"".join(data), runs)

    # Arrays

    def _array(self, attribute):
        value = self[attribute]
        if not isinstance(value, Array):
            raise InvalidOperation(f"{attribute!r} is not an array")
        return value

    def _as_part(self, array, values):
        return values if isinstance(values, Array) else Array.of(array.kind, values)

    def update_array(self, attribute, start, values):
        """Replace the elements in a range, which begins at `start`, one number for each dimension. `values` is an `Array`, or a list
        with a level for each dimension."""
        part = self._as_part(self._array(attribute), values)
        self.document.apply(ops.UpdateArray(self.id, self._find(attribute), start, part))

    def splice_array(self, attribute, start, remove=0, values=None, *, axis=0):
        """Remove elements along an axis, and insert others there. In a table, axis 0 has the rows, and 1 the columns."""
        array = self._array(attribute)
        empty = Array(array.kind, array.insert_shape(axis, 0))
        part = empty if values is None else self._as_part(array, values)
        if len(part.shape) != len(array.shape):
            raise InvalidOperation("the new elements have another number of dimensions")
        values = self._find(attribute), array.kind, axis, start, remove, part.shape[axis], part
        self.document.apply(ops.SpliceArray(self.id, *values))

    # Comments

    @property
    def comments(self):
        """The comments on this node, in the order in which they were written"""
        return [c for c in self.document.comments if c.node == self]

    def add_comment(self, text, *, author="", time=None, answers=None):
        """Add a comment, or an answer to another one. The time is now, unless there is one."""
        id = max(self.document._state.comments, default=0) + 1
        time = now() if time is None else timestamp(time)
        parent = answers.id if answers else 0
        self.document.apply(ops.AddComment(id, self.id, parent, time, author, text))
        return Comment(self.document, id)

    # As a value

    def __eq__(self, other):
        return self.document is other.document and self.id == other.id if isinstance(other, Node) else NotImplemented

    def __hash__(self):
        return hash((id(self.document), self.id))

    def __repr__(self):
        if not self.exists:
            return f"<Node {self.id}, which doesn't exist>"
        return f"<Node {self.id}{f' {self.type}' if self.type else ''}{f' {self.name!r}' if self.name else ''}>"


class Comment:
    """A comment on a node"""

    __slots__ = ("document", "id")

    def __init__(self, document, id):
        self.document = document
        self.id = id

    @property
    def _comment(self):
        return self.document._state.comment(self.id)

    @property
    def node(self):
        return Node(self.document, self._comment.node)

    @property
    def author(self):
        return self._comment.author

    @property
    def time(self):
        """Milliseconds since 1970, or 0 if it is unknown"""
        return self._comment.time

    @property
    def edited(self):
        """When the text was changed, or 0"""
        return self._comment.edited

    @property
    def text(self):
        return self._comment.text

    def set_text(self, text, *, time=None):
        time = now() if time is None else timestamp(time)
        self.document.apply(ops.SetCommentText(self.id, time, text))

    @property
    def answers_to(self):
        """The comment that this one answers, also if it was removed, or `None`"""
        parent = self._comment.parent
        return Comment(self.document, parent) if parent else None

    @property
    def answers(self):
        return [c for c in self.document.comments if c._comment.parent == self.id]

    @property
    def is_resolved(self):
        """Whether it is settled, together with its answers"""
        return self._comment.resolved

    def resolve(self, is_resolved=True):
        self.document.apply(ops.ResolveComment(self.id, is_resolved))

    @property
    def is_removed(self):
        return self._comment.removed

    def remove(self):
        """Remove the comment, but not its answers"""
        self.document.apply(ops.RemoveComment(self.id, True))

    def __eq__(self, other):
        return self.document is other.document and self.id == other.id if isinstance(other, Comment) else NotImplemented

    def __hash__(self):
        return hash((id(self.document), self.id))

    def __repr__(self):
        return f"<Comment {self.id} by {self.author!r}: {self.text!r}>"

