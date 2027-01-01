"""Random edits, after which everything has to fit together. `BINC_SEEDS=1000 python3 -m unittest tests.test_random` tries more."""

import os
import random
import unittest
import uuid
from collections import Counter
from datetime import date
from decimal import Decimal

import binc
from binc import operations as ops
from binc.arrays import Array
from binc.dump import dump_tree, show
from binc.numbers import FLOATS, INTEGERS

SEEDS = int(os.environ.get("BINC_SEEDS", 200))
FIRST = int(os.environ.get("BINC_FIRST_SEED", 0))
KINDS = ["u8", "i16", "u24", "f32", "bool", "u64"]


def shown(document):
    """What people see: names instead of ids, and no comments that were removed"""
    result, to_do = [], [(document.root, 0)]
    while to_do:
        node, depth = to_do.pop()
        attributes = {}
        for name, value in node.attributes.items():
            attributes[name] = node.spans(name) if isinstance(value, binc.Text) else node.stored(name)
        values = sorted(
            (str(k), type(v).__name__, repr(v) if isinstance(v, list) else show(v), node.unit(k) or "", node.digits(k))
            for k, v in attributes.items()
        )
        result.append((depth, node.id, node.type, node.name, values, sorted(map(str, node.tags))))
        to_do += [(child, depth + 1) for child in reversed(node.children)]
    comments = [(c.id, c.node.id, c.author, c.text, c.time, c.edited, c.is_resolved) for c in document.comments]
    return result, comments


class Editor:
    def __init__(self, seed):
        self.random = random.Random(seed)
        self.document = binc.Document()

    def word(self):
        return "".join(self.random.choices("abc éß€😀\n", k=self.random.randint(0, 6)))

    def attribute(self):
        return self.random.choice(["a", "b", "c", "strong", "link", 40])

    def node(self):
        return self.random.choice(list(self.document.root.walk()))

    def array(self, kind=None, shape=None):
        r = self.random
        kind = kind or r.choice(KINDS)
        shape = shape or [r.randint(0, 5) for _ in range(r.randint(1, 3))]
        array = Array(kind, shape)
        zeros = r.random() < 0.3
        return array if zeros else Array(kind, shape, bytes(r.choice((0, 1)) for _ in range(array.nbytes)))

    def value(self):
        r = self.random
        choices = [
            self.word,
            lambda: r.random() < 0.5,
            lambda: r.randint(-(1 << 63), 1 << 63),
            lambda: r.choice(INTEGERS)(r.randint(0, 100)),
            lambda: r.choice(FLOATS)(r.choice([0.5, float("nan"), float("inf"), -0.0])),
            lambda: uuid.UUID(int=r.getrandbits(128)),
            lambda: r.randbytes(r.randint(0, 5)),
            lambda: binc.Image(r.randint(0, 5), r.randbytes(3)),
            self.array,
            lambda: date(2027, 1, r.randint(1, 31)),
            lambda: binc.Time(r.randint(5, 9), r.randint(-9, 9)),
            lambda: r.choice(list(self.document.root.walk())),
            lambda: binc.Text(self.word()),
            lambda: binc.Text(self.word()),
            lambda: binc.Text(self.word()),
        ]
        return r.choice(choices)()

    def edit(self):
        """One edit, which may be invalid"""
        r, document, node = self.random, self.document, self.node()
        texts = [
            (n, name, v)
            for n in document.root.walk()
            for name, v in [(binc.NAME, n.name), *n.attributes.items()]
            if isinstance(v, (str, binc.Text))
        ]
        arrays = [
            (n, name, v) for n in document.root.walk() for name, v in n.attributes.items() if isinstance(v, Array)
        ]
        kind = r.randrange(27)
        if kind < 4:
            type = r.choice([None, "x", "y", 7])
            node.add(type, name=self.word(), index=r.choice([None, 0]), attributes={"a": self.value()})
        elif kind == 4:
            node.remove()
        elif kind == 5:
            node.move(self.node(), r.choice([None, 0, 1]))
        elif kind == 6:
            node.name = self.word()
        elif kind == 7:
            node.type = r.choice([None, "x", "z"])
        elif kind < 11:
            node[self.attribute()] = self.value()
        elif kind == 11:
            del node[self.attribute()]
        elif kind == 26:
            unit = r.choice(["kg", "Cel", "EUR", None])
            name = self.attribute()
            digits = r.choice([0, 2, None])
            price = Decimal(r.randrange(-9999, 9999)).scaleb(-r.randrange(4))
            r.choice([
                lambda: node.set(name, self.value(), unit),
                lambda: node.set(name, price, unit),
                lambda: node.set_unit(name, unit, digits),
            ])()
        elif kind == 12:
            tags = sorted(node.tags, key=str)
            if tags and r.random() < 0.5:
                node.remove_tag(r.choice(tags))
            else:
                node.add_tag(r.choice(["red", "blue", 9]))
        elif (kind < 17 or 23 < kind < 26) and texts:
            node, name, value = r.choice(texts)
            start = r.randint(0, len(value))
            length = r.randint(0, len(value) - start)
            if kind < 15:
                node.splice_text(name, start, length, self.word(), formats=r.choice([None, "before", "after"]))
            elif (kind == 15 or kind > 23) and isinstance(value, binc.Text):
                format = r.choice([True, None, "https://example.com", 3])
                node.format_text(name, start, length, self.attribute(), format)
            else:
                to, to_name, other = r.choice(texts)
                if r.random() < 0.4:
                    to, to_name, other = self.node(), r.choice(["c", "d"]), ""
                node.move_text(name, start, length, to, to_name, r.randint(0, len(other)))
        elif kind < 20 and arrays:
            node, name, value = r.choice(arrays)
            if kind == 17:
                start = [r.randint(0, size) for size in value.shape]
                shape = [r.randint(0, size - at) for at, size in zip(start, value.shape)]
                node.update_array(name, start, self.array(value.kind, shape))
            else:
                axis = r.randrange(len(value.shape))
                start = r.randint(0, value.shape[axis])
                new = self.array(value.kind, value.insert_shape(axis, r.randint(0, 3)))
                node.splice_array(name, start, r.randint(0, value.shape[axis] - start), new, axis=axis)
        elif kind == 20:
            on_node = node.comments
            node.add_comment(self.word(), author="ann", time=r.randint(0, 9), answers=r.choice([None, *on_node]))
        elif kind == 21 and document.comments:
            comment = r.choice(document.comments)
            r.choice([comment.remove, comment.resolve, lambda: comment.set_text(self.word(), time=5)])()
        elif kind == 22:
            id = document.add_source(uuid.UUID(int=r.randint(1, 3)), self.word(), "other.binc")
            node["b"] = binc.Reference(3, id, "Ann")


ERRORS = (binc.InvalidOperation, KeyError)


class RandomEdits(unittest.TestCase):
    def test_edits(self):
        self.made, self.reversed = Counter(), Counter()
        for seed in range(FIRST, FIRST + SEEDS):
            with self.subTest(seed=seed):
                self.run_one(seed)
        # Does this test everything?
        if SEEDS >= 200:
            known = set(ops.READ) - {ops.TRANSACTION, ops.CHECKPOINT, ops.SNAPSHOT, *(n.number for n in INTEGERS + FLOATS)}
            self.assertEqual(known - self.made.keys(), set())
            self.assertEqual(known - self.reversed.keys(), set())

    def count(self, document):
        """Count the operations in the history, and those that are reversed"""
        reverse = document._reverse

        def counted(index):
            end = document._ends[index]
            change = next(c for c, e in zip(document.history(), document._ends) if e == end)
            self.reversed.update(o.number for o in change.operations)
            return reverse(index)

        document._reverse = counted

    def run_one(self, seed):
        editor = Editor(seed)
        document, r = editor.document, editor.random
        self.count(document)
        document.shared = r.random() < 0.2
        states = [shown(document)]  # Before each edit that can be undone
        undone = []
        revisions = {0: dump_tree(document)}
        for _ in range(40):
            self.assertEqual(document.hash, binc.Document.from_bytes(document.to_bytes()).hash)
            before, bytes_before = document._state.lasts(), document.to_bytes()
            tree = dump_tree(document)
            action = r.random()
            if action < 0.12:
                if not document.can_undo:
                    self.assertTrue(all(state == states[0] for state in states))
                if document.undo():
                    undone.append(states.pop())
                    # An edit that changed nothing can be passed over
                    while states[-1] == undone[-1] != shown(document):
                        states.pop()
                    self.assertEqual(shown(document), states[-1])
                else:
                    self.assertTrue(all(state == states[0] for state in states))
                    del states[1:]
            elif action < 0.2:
                self.assertEqual(document.can_redo, bool(undone))
                if document.redo():
                    states.append(undone.pop())
                    self.assertEqual(shown(document), states[-1])
            elif action < 0.25:
                document.add_snapshot("v", time=1)
            elif action < 0.28:
                document.add_checkpoint()
            else:
                try:
                    with document.transaction("m" * (r.random() < 0.3)):
                        for _ in range(r.randint(1, 4)):
                            if r.random() < 0.3:
                                with self.assertRaises(ZeroDivisionError), document.transaction():
                                    inner = dump_tree(document)
                                    try:
                                        editor.edit()
                                    except ERRORS:
                                        self.assertEqual(dump_tree(document), inner)
                                    raise ZeroDivisionError
                                self.assertEqual(dump_tree(document), inner)
                            editor.edit()
                except ERRORS:
                    self.assertEqual(document.to_bytes(), bytes_before)
                    self.assertEqual(document._state.lasts(), before)
                    self.assertEqual(dump_tree(document), tree)
                else:
                    data = document.to_bytes()
                    numbers = [o.number for o in list(document.history())[-1].operations] if data != bytes_before else []
                    if numbers:
                        only_names = all(n in (5, 7, 20, 33) for n in numbers)
                        states.append(shown(document))
                        self.assertFalse(only_names)
                    if data != bytes_before:
                        undone.clear()
            revisions = {n: t for n, t in revisions.items() if n < document.revision}
            revisions[document.revision] = dump_tree(document)
            again = binc.Document.from_bytes(document.to_bytes())
            self.assertTrue(again._state.is_same_as(document._state))
            self.assertEqual((again.hash, again.revision), (document.hash, document.revision))
            self.assertEqual(list(again._ends), list(document._ends))
            self.assertEqual((again._fixed, list(again._checkpoints)), (document._fixed, list(document._checkpoints)))

        for change in document.history():
            self.made.update(o.number for o in change.operations)
            if change.end in revisions:
                self.assertEqual(dump_tree(document.at(change.end)), revisions[change.end])
        self.check_compaction(document, r)
        # What was loaded can be undone as well
        again = binc.Document.from_bytes(document.to_bytes())
        while again.undo():
            pass
        self.assertEqual(len(again.root.children), 0)

    def check_compaction(self, document, r):
        changes = list(document.history())
        if not changes:
            return
        change = r.choice(changes)
        new = document.compact(change.end)
        self.assertEqual(shown(new), shown(document))
        self.assertTrue(new._state.is_same_as(document._state))
        self.assertIsNone(new.compact(next(new.history()).end))
        later = [c for c in changes if c.end > change.end and c.kind != "checkpoint"]
        new_later = [c for c in new.history() if c.kind != "checkpoint"][-len(later) :] if later else []
        for old, copied in zip(later, new_later, strict=True):
            self.assertEqual(shown(new.at(copied.end)), shown(document.at(old.end)))


if __name__ == "__main__":
    unittest.main()
