"""Removing old history. The result starts with operations that make the document as it was then."""

from uuid import uuid4

from . import operations as ops
from .document import CHECKPOINT_DISTANCE, COMPACTED, Document, _operations
from .encoding import Reader, read_frame
from .errors import BincError
from .hashing import blake3
from .times import timestamp


def compact(document, revision, before):
    if document._edit:
        raise BincError("the transaction isn't finished")
    if document.problem:
        raise BincError(f"the history can't be removed: {document.read_only}")
    if document._has_unknown:
        raise BincError("the document was edited with a newer version, so its history can't be removed here")

    changes = [c for c in document.history()]
    beginning = document._beginning
    if before is not None:
        limit, revision = timestamp(before), 0
        for change in changes:
            # Not every change has a time. Such a one may be as new as the next one that has.
            if change.time and change.time >= limit:
                break
            if change.time:
                revision = change.end
    kept = 0 if revision is None else sum(1 for c in changes if c.end > revision)
    count = len(changes) - kept
    position = document._start(count)
    if position <= beginning:
        return None

    time = max((c.time for c in changes[:count]), default=0)
    state = document.at(changes[count - 1].end)._state
    later = bytes(document._data[position:])
    parts, length = [[]], 0
    for operation in _make_state(state, later):
        encoded = operation.encode()
        if length and length + len(encoded) > CHECKPOINT_DISTANCE:
            parts.append([])
            length = 0
        length += len(encoded)
        parts[-1].append(encoded)

    writer = _Writer()
    for number, part in enumerate(parts, 1):
        message = COMPACTED if len(parts) == 1 else f"{COMPACTED} ({number} of {len(parts)})"
        writer.add(ops.Transaction(len(part), uuid4(), time, "", message).encode() + b"".join(part))
    for index in range(count, len(changes)):
        data = bytes(document._data[document._start(index) : document._ends[index]])
        # Checkpoints have the hash of the old file
        if read_frame(data, 0)[0] != ops.CHECKPOINT:
            writer.add(data)

    # Somebody is about to replace the only copy, so make sure that it is right
    result = Document.from_bytes(writer.data)
    if not document._state.is_same_as(result._state):
        raise BincError("the document would not be the same afterwards, which is a bug")
    return result


class _Writer:
    def __init__(self):
        self.data = bytearray(Document().to_bytes())
        self.piece = 0

    def add(self, transaction):
        self.data += transaction
        if len(self.data) - self.piece >= CHECKPOINT_DISTANCE:
            checkpoint = ops.Checkpoint(blake3(bytes(self.data[self.piece :]))).encode()
            self.piece = len(self.data)
            self.data += checkpoint


def _make_state(state, later):
    """Operations that make a state from an empty document. `later` has those that follow."""
    result = [ops.DefineTypeName(*n) for n in sorted(state.types.by_id.items())]
    result += [ops.DefineAttributeName(*n) for n in sorted(state.attributes.by_id.items())]
    result += [ops.DefineTagName(*n) for n in sorted(state.tags.by_id.items())]
    result += [ops.SetSource(s.id, s.document, s.name, s.address) for _, s in sorted(state.sources.items())]

    # New ids are higher than all that were ever used, also those of nodes, types, attributes and tags that are gone
    last = state.last_node
    helper = last if last and last not in state.nodes else None
    names = (state.types, ops.SetType, 0), (state.attributes, ops.RemoveAttribute, -1), (state.tags, ops.RemoveTag, -1)
    for kind, operation, first in names:
        if kind.last > max(kind.by_id, default=first):
            result.append(operation(0, kind.last))
    if helper:
        result += [ops.AddNode(helper, 0, 0, 0), ops.RemoveNode(helper)]

    root = state.nodes[0]
    if root.type or any(isinstance(o, ops.SetType) for o in result):
        result.append(ops.SetType(0, root.type))
    result += ops.content_operations(state, 0)
    for index, id in enumerate(root.children):
        for operation in ops.add_operations(state, id):
            if isinstance(operation, ops.AddNode) and operation.id == id:
                operation.index = index
            result.append(operation)
    return result + _make_comments(state, later)


def _make_comments(state, later):
    comments = state.comments
    whole = {id for id, c in comments.items() if state.is_shown(c)}
    # The history that is kept can restore a comment, or the node that it is on
    for number, r in _operations(later):
        operation = ops.read_operation(number, Reader(r.data, r.position, r.end))
        if isinstance(operation, (ops.SetCommentText, ops.ResolveComment, ops.RemoveComment)):
            whole.add(operation.id)
        elif isinstance(operation, ops.AddComment):
            whole.add(operation.parent)
        elif isinstance(operation, ops.AddNode) and operation.id not in state.nodes:
            whole.update(id for id, c in comments.items() if c.node == operation.id)
    whole &= comments.keys()
    # Of others, only that there was one, for the answers to it
    kept = set(whole)
    for id in sorted(comments, reverse=True):
        if id in kept and comments[id].parent:
            kept.add(comments[id].parent)

    # A comment can only be added while its node exists
    gone = sorted({comments[id].node for id in kept} - state.nodes.keys())
    end = len(state.nodes[0].children)
    result = [ops.AddNode(node, 0, 0, end + i) for i, node in enumerate(gone)]
    for id in sorted(kept):
        c = comments[id]
        if id not in whole:
            result += [ops.AddComment(id, c.node, c.parent, 0, "", ""), ops.RemoveComment(id, True)]
            continue
        result.append(ops.AddComment(id, c.node, c.parent, c.time, c.author, "" if c.edited else c.text))
        if c.edited:
            result.append(ops.SetCommentText(id, c.edited, c.text))
        if c.resolved:
            result.append(ops.ResolveComment(id, True))
        if c.removed:
            result.append(ops.RemoveComment(id, True))
    result += [ops.RemoveNode(node) for node in gone]

    # The next one must not get an id that was used
    last = max(comments, default=0)
    if last and last not in kept:
        result += [ops.AddComment(last, 0, 0, 0, "", ""), ops.RemoveComment(last, True)]
    return result
