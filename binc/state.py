"""The document at some point of its history: what operations change"""

from .errors import InvalidOperation
from .texts import Text
from .values import is_same


NO_UNIT = ("", 0)


class NodeData:
    """What is known about a node. Applications use `Node` instead."""

    __slots__ = ("parent", "type", "name", "children", "attributes", "units", "tags")

    def __init__(self, parent, type_id):
        self.parent = parent
        self.type = type_id
        self.name = ""
        self.children = []
        self.attributes = {}
        self.units = None  # A dictionary of units with their digits behind the point, only for nodes that have any
        self.tags = frozenset()


class CommentData:
    __slots__ = ("id", "node", "parent", "time", "author", "text", "edited", "resolved", "removed")

    def __init__(self, id, node, parent, time, author, text):
        self.id, self.node, self.parent = id, node, parent
        self.time, self.author, self.text = time, author, text
        self.edited = 0
        self.resolved = self.removed = False

    def key(self):
        return tuple(getattr(self, name) for name in self.__slots__)


class Source:
    """Another document that this one refers to. `document` is its `binc.id`, and `address` can be relative to this one."""

    __slots__ = ("id", "document", "name", "address")

    def __init__(self, id, document, name, address):
        self.id, self.document, self.name, self.address = id, document, name, address

    def __eq__(self, other):
        if not isinstance(other, Source):
            return NotImplemented
        return all(getattr(self, name) == getattr(other, name) for name in self.__slots__)

    __hash__ = None

    def __repr__(self):
        return f"<Source {self.id}: {self.name!r} at {self.address!r}>"


class Names:
    """The names of types, attributes or tags, in both directions"""

    __slots__ = ("by_id", "by_name", "last")

    def __init__(self, last):
        self.by_id = {}
        self.by_name = {}
        self.last = last  # The highest id that was ever used, also without a name

    def define(self, id, name, log):
        if self.by_name.get(name, id) != id:
            raise InvalidOperation(f"another id already has the name {name!r}")
        old = self.by_id.get(id)
        self._set(id, name)
        if id > self.last:
            self.last = id
        if log is not None:
            log.append(lambda: self._set(id, old))

    def _set(self, id, name):
        old = self.by_id.pop(id, None)
        if old is not None:
            del self.by_name[old]
        if name is not None:
            self.by_id[id] = name
            self.by_name[name] = id


class State:
    """All nodes and names. If `apply` gets a list, it adds functions to it that take everything back, in reverse order."""

    def __init__(self):
        self.nodes = {0: NodeData(None, 0)}
        self.types = Names(0)
        self.attributes = Names(-1)
        self.tags = Names(-1)
        self.sources = {}
        self.comments = {}
        self.last_node = 0

    def lasts(self):
        return self.last_node, self.types.last, self.attributes.last, self.tags.last

    def restore_lasts(self, lasts):
        self.last_node, self.types.last, self.attributes.last, self.tags.last = lasts

    def node(self, id):
        node = self.nodes.get(id)
        if node is None:
            raise InvalidOperation(f"node {id} doesn't exist")
        return node

    def comment(self, id):
        comment = self.comments.get(id)
        if comment is None:
            raise InvalidOperation(f"comment {id} doesn't exist")
        return comment

    def text(self, node, field):
        """The name of a node (0) or an attribute (its id + 1), as a text, and whether it can have formats"""
        value = node.name if field == 0 else node.attributes.get(field - 1)
        if type(value) is str:
            return Text(value), False
        if type(value) is Text:
            return value, True
        raise InvalidOperation("the attribute is not a text")

    def set_text(self, node, field, text, has_formats, log):
        value = text if has_formats else text.string
        if field == 0:
            old = node.name
            node.name = value
            if log is not None:
                log.append(lambda: setattr(node, "name", old))
        else:
            self.set_attribute(node, field - 1, value, log)

    def set_attribute(self, node, attribute, value, log):
        attributes = node.attributes
        if log is not None:
            if attribute in attributes:
                old = attributes[attribute]
                log.append(lambda: attributes.__setitem__(attribute, old))
            else:
                log.append(lambda: attributes.pop(attribute, None))
        attributes[attribute] = value

    def set_unit(self, node, attribute, unit, log):
        """Set what the value is measured in, and how many digits are behind the point"""
        old = node.units
        units = {**(old or {}), attribute: unit}
        if unit == NO_UNIT:
            del units[attribute]
        node.units = units or None
        if log is not None:
            log.append(lambda: setattr(node, "units", old))

    def walk(self, id=0):
        """The ids of a node and of everything below it, in the order in which they are shown"""
        nodes, to_do = self.nodes, [id]
        while to_do:
            id = to_do.pop()
            yield id
            to_do += reversed(nodes[id].children)

    def is_shown(self, comment):
        return not comment.removed and comment.node in self.nodes

    def is_same_as(self, other):
        """Whether two documents are the same, without comments that aren't shown"""
        names = ((getattr(self, n), getattr(other, n)) for n in ("types", "attributes", "tags"))
        if any((a.by_id, a.last) != (b.by_id, b.last) for a, b in names):
            return False
        if self.sources != other.sources or self.last_node != other.last_node:
            return False
        if max(self.comments, default=0) != max(other.comments, default=0) or len(self.nodes) != len(other.nodes):
            return False
        shown = [[c.key() for _, c in sorted(s.comments.items()) if s.is_shown(c)] for s in (self, other)]
        if shown[0] != shown[1]:
            return False
        for id, a in self.nodes.items():
            b = other.nodes.get(id)
            if b is None or any(getattr(a, n) != getattr(b, n) for n in ("parent", "type", "name", "children", "units", "tags")):
                return False
            if a.attributes.keys() != b.attributes.keys():
                return False
            if not all(is_same(value, b.attributes[key]) for key, value in a.attributes.items()):
                return False
        return True
