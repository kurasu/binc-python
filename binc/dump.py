"""The text forms of a document that the conformance tests of binc compare"""

import hashlib
from io import StringIO

from .arrays import Array
from .numbers import Float
from .texts import Text, decode_formats
from .times import Time
from .values import Image, Reference, kind_of

_ESCAPES = {i: f"\\x{i:02x}" for i in (*range(32), 127)} | {ord('"'): '\\"', ord("\\"): "\\\\"}


def quote(text):
    return f'"{text.translate(_ESCAPES)}"'


def _show_data(length, blocks):
    if length > 64:
        hash = hashlib.sha256()
        for block in blocks:
            hash.update(block)
        return f"{length} sha256 {hash.hexdigest()}"
    return f"{length} {b''.join(blocks).hex()}".rstrip()


def show(value):
    if isinstance(value, str):
        return quote(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Float):
        return value.raw.hex()
    if isinstance(value, bytes):
        return _show_data(len(value), [value])
    if isinstance(value, Image):
        return f"{value.format} {_show_data(len(value.data), [value.data])}"
    if isinstance(value, Array):
        return f"{value.kind} {'x'.join(map(str, value.shape))} {_show_data(value.nbytes, value.blocks(1 << 20))}"
    if isinstance(value, Time):
        return f"{value.kind} {value.value}" + (f" {quote(value.zone)}" if value.zone else "")
    if isinstance(value, Reference):
        return f"{value.source} {value.node}" + (f" {quote(value.name)}" if value.name else "")
    if isinstance(value, Text):
        result, start = quote(value.string), 0
        for length, formats in value.runs:
            if formats:
                result += f" {start}+{length}"
                result += "".join(f" {id}={show(v)}" for id, v in sorted(decode_formats(formats).items()))
            start += length
        return result
    return str(value)


def dump_tree(document):
    """All names, nodes, sources and comments"""
    state, out = document._state, StringIO()
    for kind, names in (("type", state.types), ("attribute", state.attributes), ("tag", state.tags)):
        for id, name in sorted(names.by_id.items()):
            out.write(f"{kind} {id} {quote(name)}\n")
    for id, source in sorted(state.sources.items()):
        out.write(f"source {id} {source.document} {quote(source.name)} {quote(source.address)}\n")
    to_do = [(0, "")]
    while to_do:
        id, indent = to_do.pop()
        node = state.nodes[id]
        type = f" type {node.type}" if node.type else ""
        name = f" name {quote(node.name)}" if node.name else ""
        out.write(f"{indent}node {id}{type}{name}\n")
        for attribute, value in sorted(node.attributes.items(), key=lambda a: a[0]):
            out.write(f"{indent} set {attribute} {kind_of(value)} {show(value)}\n")
            if node.units and attribute in node.units:
                unit, digits = node.units[attribute]
                out.write(f"{indent} unit {attribute} {quote(unit)}{f' {digits}' if digits else ''}\n")
        for tag in sorted(node.tags):
            out.write(f"{indent} tag {tag}\n")
        to_do += [(child, indent + " ") for child in reversed(node.children)]
    for id, c in sorted(state.comments.items()):
        out.write(f"comment {id} node {c.node}")
        out.write(f" parent {c.parent}" * (c.parent > 0) + f" time {c.time}" * (c.time > 0))
        out.write(f" author {quote(c.author)} text {quote(c.text)}" + f" edited {c.edited}" * (c.edited > 0))
        out.write(" resolved" * c.resolved + " removed" * c.removed + "\n")
    return out.getvalue()


def dump_info(document):
    """What was found when the document was read"""
    if document.problem:
        problem = f"{document.problem.kind} {document.problem.operation}"
    else:
        problem = "torn" if document.is_torn else "none"
    return (
        f"problem {problem}\n"
        f"complete {'yes' if document.is_complete else 'no'}\n"
        f"revision {document.revision}\n"
        f"transactions {len(document._ends)}\n"
        f"length {len(document._data)}\n"
        f"hash {document.hash.hex()}\n"
    )

