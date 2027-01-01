"""What applications use"""

import os
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import binc
from binc import hashing, packing
from binc import operations as ops
from binc.dump import dump_info, dump_tree
from binc.encoding import frame, string, varint

FOLDER = Path(__file__).parents[1]


def again(document):
    return binc.Document.from_bytes(document.to_bytes())


class Nodes(unittest.TestCase):
    def test_tree(self):
        d = binc.Document()
        shopping = d.root.add("list", name="Shopping", tags=["urgent"])
        milk = shopping.add("item", name="Milk", attributes={"amount": 2, "done": False})
        bread = shopping.add("item", name="Bread", index=0)
        self.assertEqual([n.name for n in shopping.children], ["Bread", "Milk"])
        bread.move(shopping)
        self.assertEqual([n.name for n in shopping.children], ["Milk", "Bread"])
        self.assertEqual((bread.index, bread.parent, shopping.parent.parent), (1, shopping, None))
        self.assertEqual((milk["amount"], milk.type, milk.attributes), (2, "item", {"amount": 2, "done": False}))
        self.assertEqual(shopping.tags, {"urgent"})
        self.assertEqual(list(d.find(type="item")), [milk, bread])
        self.assertEqual(list(d.find(name="Milk")), [milk])
        self.assertEqual(dump_tree(again(d)), dump_tree(d))
        del milk["done"]
        self.assertNotIn("done", milk)
        self.assertEqual(milk.get("done", 5), 5)
        for wrong in ("done", "nobody has this"):
            with self.assertRaises(KeyError):
                milk[wrong]
        with self.assertRaises(TypeError):
            list(milk)
        shopping.remove()
        self.assertFalse(milk.exists)
        with self.assertRaises(binc.InvalidOperation):
            milk.name = "Oat milk"
        self.assertIn("doesn't exist", repr(milk))
        # A new node never gets an id that was used
        self.assertEqual(d.root.add().id, 4)

    def test_ids_without_names(self):
        """They count as used, so a new name never gets one of them"""
        d = binc.Document()
        node = d.root.add(3)
        node[5] = 1
        node.add_tag(7)
        node.add(4)
        self.assertEqual((node.type, node.attributes, node.tags), (3, {5: 1}, {7}))
        node.add("x", attributes={"a": 1}, tags=["t"])
        self.assertEqual((d.types, d.attributes, d.tags), ({5: "x"}, {6: "a"}, {8: "t"}))
        node.format_text  # noqa: B018
        node["text"] = binc.Text("abc")
        node.format_text("text", 0, 1, 20)
        node["b"] = 1
        self.assertEqual(max(d.attributes), 21)

    def test_ids_after_undo(self):
        """Undo and failed edits lead to the same ids as reading the file again"""

        def new_ids(d):
            with d.transaction():
                d.root["a"] = 1
                d.root.add_tag("t")
                d.root.type = "x"
            ids = max(d.attributes), max(d.tags), max(d.types)
            d.undo()
            return ids

        d = binc.Document()
        for operation in (ops.SetAttribute(0, 0, True), ops.SetAttribute(0, 7, True), ops.SetTag(0, 4), ops.SetType(0, 3)):
            d.apply(operation)
        for document in (d, d, again(d)):
            self.assertEqual(new_ids(document), (8, 5, 4))
        # Also if the attribute is gone, or was never there
        d.root[9] = True
        del d.root[9]
        self.assertEqual(new_ids(d), (10, 5, 4))
        d.apply(ops.RemoveTag(0, 11))
        d.apply(ops.SetUnit(0, 12, "kg"))
        self.assertEqual(new_ids(d), (13, 12, 4))
        with self.assertRaises(binc.InvalidOperation), d.transaction():
            d.root.add_tag(20)
            d.apply(ops.SetTag(99, 0))
        self.assertEqual(new_ids(d), (13, 12, 4))
        d.undo()
        d.undo()
        self.assertEqual(new_ids(d), (10, 5, 4))
        self.assertEqual(new_ids(again(d)), (10, 5, 4))

    def test_ids_of_formats_without_effect(self):
        """An operation has used them, even if the range is empty"""
        text = varint(0) + varint(1) + string("a") + bytes((1, 0, 1, 30, 8, 1))
        d = binc.Document.from_bytes(binc.Document().to_bytes() + frame(87, text))
        other = binc.Document()
        d.root["x"] = other.root["x"] = d.root[1]
        self.assertEqual((d.attributes, again(d).attributes), ({31: "x"}, {31: "x"}))
        # It is not written, so it isn't used in the other document
        for document in (other, again(other)):
            document.root["y"] = 1
            self.assertEqual(document.attributes, {0: "x", 1: "y"})

    def test_units(self):
        d = binc.Document()
        node = d.root.add("item")
        node.set("weight", 82.5, "kg")
        node["count"] = 2
        self.assertEqual((node["weight"], node.unit("weight")), (82.5, "kg"))
        self.assertEqual((node.unit("count"), node.unit("other")), (None, None))
        node["weight"] = 83.5
        self.assertEqual(node.unit("weight"), "kg")
        self.assertEqual(dump_tree(again(d)), dump_tree(d))
        self.assertEqual(dump_tree(d.compact()), dump_tree(d))
        # It goes with the attribute, and with the node, and undo brings it back
        for remove in (lambda: node.__delitem__("weight"), node.remove):
            before = dump_tree(d)
            remove()
            self.assertNotIn("kg", dump_tree(d))
            d.undo()
            self.assertEqual(dump_tree(d), before)
        del node["weight"]
        node["weight"] = 1.5
        self.assertIsNone(node.unit("weight"))
        node.set_unit("weight", "g")
        node.set_unit("weight", None)
        self.assertIsNone(node.unit("weight"))
        # Undo that adds edits writes both
        node.set("weight", 1.5, "kg")
        d.shared = True
        node["weight"] = 2.5
        d.undo()
        last = list(d.history())[-1].operations
        self.assertEqual([type(o) for o in last], [ops.SetAttribute, ops.SetUnit])
        for wrong in ("done", "nobody has this"):
            with self.assertRaises(KeyError):
                node.set_unit(wrong, "kg")
        # Somebody else has removed the attribute
        del node["weight"]
        d.apply(ops.SetUnit(node.id, 0, "kg"))
        node["weight"] = 1.5
        self.assertIsNone(node.unit("weight"))
        self.assertEqual(ops.SetUnit(0, 0, "kg").encode(), bytes.fromhex("58 05 00 00 02 6b 67"))

    def test_exact_numbers(self):
        d = binc.Document()
        node = d.root.add("item")
        node.set("price", Decimal("19.99"), "EUR")
        self.assertEqual(str(node["price"]), "19.99")
        self.assertEqual((node.unit("price"), node.digits("price"), node.stored("price")), ("EUR", 2, 1999))
        self.assertEqual(node.get("price"), node.attributes["price"])
        # Nobody gets a hundred times as much, and the point stays where it is
        node["price"] = 20
        self.assertEqual((str(node["price"]), node.stored("price")), ("20.00", 2000))
        node["price"] += Decimal("0.5")
        self.assertEqual((str(node["price"]), node.unit("price")), ("20.50", "EUR"))
        node["price"] = Decimal("19.999")
        self.assertEqual((str(node["price"]), node.digits("price")), ("19.999", 3))
        self.assertEqual(dump_tree(again(d)), dump_tree(d))
        self.assertEqual(dump_tree(d.compact()), dump_tree(d))
        before = dump_tree(d)
        for change in (lambda: node.set_unit("price", "EUR", 2), lambda: node.__delitem__("price"), node.remove):
            change()
            self.assertNotEqual(dump_tree(d), before)
            d.undo()
            self.assertEqual(dump_tree(d), before)
        # A float has its own point
        node["price"] = 1.5
        self.assertEqual((node["price"], node.digits("price"), node.unit("price")), (1.5, 0, "EUR"))
        # Numbers keep their type, without a unit
        node["version"] = binc.U8(1)
        node["version"] = Decimal("1.10")
        self.assertEqual((str(node["version"]), node.stored("version").kind, node.unit("version")), ("1.10", "u8", None))
        with self.assertRaises(binc.InvalidOperation):
            node["version"] = binc.U8(3)
        node["prices"] = binc.Array.of("i64", [1999, 50])
        node.set_unit("prices", "EUR", 2)
        self.assertEqual(node.digits("prices"), 2)
        for largest in ("184467440737095516.15", "-92233720368547758.08", "0.00", "1E+3"):
            node["largest"] = Decimal(largest)
            self.assertEqual(node["largest"], Decimal(largest))
            del node["largest"]
        for wrong in ("184467440737095516.16", "NaN", "Infinity", "1E+999999", "1E-999"):
            with self.assertRaises(binc.InvalidOperation):
                node["wrong"] = Decimal(wrong)
        self.assertEqual(ops.SetUnit(0, 0, "EUR", 2).encode(), bytes.fromhex("58 07 00 00 03 45 55 52 02"))

    def test_values(self):
        d = binc.Document()
        berlin = ZoneInfo("Europe/Berlin")
        id = uuid4()
        values = {
            "text": ("a\0é😀", str, "a\0é😀"),
            "yes": (True, bool, True),
            "int": (-5, binc.I64, -5),
            "large": ((1 << 64) - 1, binc.U64, (1 << 64) - 1),
            "float": (0.1, binc.F64, 0.1),
            "byte": (binc.U8(255), binc.U8, 255),
            "f32": (binc.F32(0.1), binc.F32, 0.10000000149011612),
            "id": (id, UUID, id),
            "data": (b"\0\xff", bytes, b"\0\xff"),
            "bytes": (bytearray(b"ab"), bytes, b"ab"),
            "moment": (datetime(2027, 1, 11, 18, tzinfo=berlin), binc.Time, binc.Time(1, 1799686800000)),
            "clock": (datetime(2027, 1, 11, 18), binc.Time, binc.Time(2, 1799690400000)),
            "day": (date(2027, 3, 20), binc.Time, binc.Time(3, 20897)),
            "length": (timedelta(minutes=-1), binc.Time, binc.Time(5, -60000)),
            "node": (d.root, binc.Reference, binc.Reference(0)),
            "image": (binc.Image.of(b"\x89PNG\r\n\x1a\n"), binc.Image, binc.Image(1, b"\x89PNG\r\n\x1a\n")),
        }
        for name, (value, _, _) in values.items():
            d.root[name] = value
        for document in (d, again(d)):
            for name, (_, kind, expected) in values.items():
                self.assertIs(type(document.root[name]), kind, name)
                self.assertEqual(document.root[name], expected, name)
        self.assertEqual(d.follow(d.root["node"]), d.root)
        for wrong in ([1], None, 1j):
            with self.assertRaises(TypeError):
                d.root["int"] = wrong
        for wrong in (1 << 64, -(1 << 63) - 1):
            with self.assertRaises(binc.InvalidOperation):
                d.root["int"] = wrong
        with self.assertRaises(ValueError):
            d.root["text"] = "\ud800"
        self.assertEqual(d.root["int"], -5)

    def test_numbers_keep_their_type(self):
        d = binc.Document()
        d.root["n"] = binc.U8(250)
        d.root["n"] += 5
        self.assertIs(type(d.root["n"]), binc.U8)
        d.root["n"] += 1
        self.assertEqual((type(d.root["n"]), d.root["n"]), (binc.I64, 256))
        d.root["f"] = binc.F32(1.5)
        d.root["f"] *= 2
        self.assertEqual(repr(d.root["f"]), "F32(3.0)")
        for kind, value in ((binc.U24, 1 << 24), (binc.I24, 1 << 23), (binc.U8, -1), (binc.F32, 1e39)):
            with self.assertRaises(ValueError):
                kind(value)
        self.assertEqual((str(binc.U24(5)), f"{binc.I8(-5)}", repr(binc.U24(5)), str(binc.F64(1.5))), ("5", "-5", "U24(5)", "1.5"))

    def test_failed_transaction(self):
        d = binc.Document()
        node = d.root.add("a", name="A")
        data = d.to_bytes()
        with self.assertRaises(ZeroDivisionError), d.transaction():
            node.add("b", name="B")
            node.name = "C"
            1 / 0  # noqa: B018
        self.assertEqual((d.to_bytes(), node.name, node.children, d.types), (data, "A", [], {1: "a"}))
        with d.transaction("Both", author="ann", time=datetime(2026, 1, 1, tzinfo=UTC)):
            node.name = "D"
            with self.assertRaises(ZeroDivisionError), d.transaction():
                node.name = "E"
                1 / 0  # noqa: B018
            self.assertEqual(node.name, "D")
            with self.assertRaises(ValueError), d.transaction("a message"):
                pass
        change = list(d.history())[-1]
        self.assertEqual((change.author, change.message, change.time), ("ann", "Both", 1767225600000))
        self.assertEqual([type(o) for o in change.operations], [ops.SetName])

    def test_comments(self):
        d = binc.Document()
        node = d.root.add(name="Milk")
        question = node.add_comment("Which one?", author="ann", time=1)
        answer = node.add_comment("Oat", author="bob", answers=question)
        answer.set_text("Oat milk", time=2)
        question.resolve()
        self.assertEqual((question.answers, answer.answers_to, node.comments), ([answer], question, [question, answer]))
        self.assertEqual((question.is_resolved, answer.text, answer.edited), (True, "Oat milk", 2))
        self.assertGreater(answer.time, 1767225600000)
        question.remove()
        self.assertEqual(d.comments, [answer])
        node.remove()
        self.assertEqual(d.comments, [])
        d.undo()
        self.assertEqual(again(d).comments[0].text, "Oat milk")


class Texts(unittest.TestCase):
    def setUp(self):
        self.d = binc.Document()
        self.node = self.d.root.add("paragraph")
        self.node.set_spans("text", [("We ", {}), ("gö", {"strong": True}), (" home", {})])

    def test_editing(self):
        node = self.node
        node.splice_text("text", 5, 0, "es")
        self.assertEqual(node.spans("text"), [("We ", {}), ("göes", {"strong": True}), (" home", {})])
        node.splice_text("text", 3, 0, "x", formats="after")
        node.splice_text("text", 0, 0, "y")
        self.assertEqual(node.spans("text"), [("yWe ", {}), ("xgöes", {"strong": True}), (" home", {})])
        node.format_text("text", 5, 6, "link", "https://example.com")
        link = {"link": "https://example.com"}
        expected = [("yWe ", {}), ("x", {"strong": True}), ("göes", {"strong": True} | link), (" h", link), ("ome", {})]
        self.assertEqual(node.spans("text"), expected)
        node.format_text("text", 0, 14, "link", None)
        self.assertEqual(node.spans("text"), [("yWe ", {}), ("xgöes", {"strong": True}), (" home", {})])
        self.assertEqual(again(self.d).root.children[0]["text"], node["text"])
        self.assertEqual((str(node["text"]), len(node["text"])), ("yWe xgöes home", 14))

    def test_split_and_join(self):
        node, d = self.node, self.d
        with d.transaction():
            new = d.root.add("paragraph", index=node.index + 1)
            node.move_text("text", 4, 6, new, "text")
        self.assertEqual(node.spans("text"), [("We ", {}), ("g", {"strong": True})])
        self.assertEqual(new.spans("text"), [("ö", {"strong": True}), (" home", {})])
        with d.transaction():
            new.move_text("text", 0, len(new["text"]), node, "text", len(node["text"]))
            new.remove()
        self.assertEqual(node.spans("text"), [("We ", {}), ("gö", {"strong": True}), (" home", {})])

    def test_names_and_strings(self):
        node = self.node
        node.name = "milk"
        node.splice_text(binc.NAME, 0, 1, "M")
        node["note"] = "ö😀b"
        node.splice_text("note", 1, 1, "–")
        node.move_text("note", 0, 2, node, binc.NAME, 4)
        self.assertEqual((node.name, node["note"]), ("Milkö–", "b"))
        for wrong in (lambda: node.format_text("note", 0, 1, "strong"), lambda: node.splice_text("note", 2, 0)):
            with self.assertRaises(binc.InvalidOperation):
                wrong()
        with self.assertRaises(binc.InvalidOperation):
            node.move_text("note", 0, 1, node, "text")

    def test_undo_restores_formats(self):
        """Also if the history can't be shortened"""
        node, before = self.node, self.node["text"]
        node.format_text("text", 1, 6, "color", binc.U24(5))
        colored = node["text"]
        for edit in (
            lambda: node.splice_text("text", 0, 9, "x"),
            lambda: node.format_text("text", 0, 10, "color", binc.I32(5)),
            lambda: node.format_text("text", 0, 10, "strong", None),
            lambda: node.move_text("text", 2, 5, self.d.root, "other"),
            lambda: node.__delitem__("text"),
        ):
            edit()
            self.d.add_snapshot()
            changed, length = node.get("text"), len(self.d.to_bytes())
            self.d.undo()
            self.assertEqual(node["text"], colored)
            self.assertNotIn("other", self.d.root)
            self.assertGreater(len(self.d.to_bytes()), length)
            self.d.redo()
            self.assertEqual(node.get("text"), changed)
            self.d.undo()
        self.d.undo()
        self.assertEqual(node["text"], before)

    def test_formats_of_empty_ranges(self):
        """They count for nothing, but have to be valid"""
        empty = lambda name, value: frame(87, b"\0\0\1a\1\0\1" + varint(name) + value)  # noqa: E731
        header = binc.Document().to_bytes()
        for name, value, is_valid in (
            (1, b"\x08\1", True),
            (1, b"\x56\0\5\0", True),
            (1 << 31, b"\x08\1", False),
            (1, b"\x56\1\5\0", False),
        ):
            document = binc.Document.from_bytes(header + empty(name, value), strict=False)
            self.assertEqual(document.problem is None, is_valid)

    def test_formats_have_types(self):
        """For Python, `True == 1`"""
        node = self.node
        node.set_spans("text", [("a", {"x": True}), ("b", {"x": binc.U8(1)}), ("c", {"x": binc.F32(1)})])
        self.assertEqual(len(again(self.d).root.children[0].spans("text")), 3)
        with self.assertRaises(binc.InvalidOperation):
            node.format_text("text", 0, 1, "x", b"")


class Arrays(unittest.TestCase):
    def test_editing(self):
        d = binc.Document()
        d.root["table"] = binc.Array.of("i16", [[1, 2, 3], [4, 5, 6]])
        d.root.update_array("table", (0, 1), [[7, 8], [9, -1]])
        self.assertEqual(d.root["table"].tolist(), [[1, 7, 8], [4, 9, -1]])
        d.root.splice_array("table", 1, 0, [[11], [12]], axis=1)
        d.root.splice_array("table", 0, 1)
        self.assertEqual(d.root["table"].tolist(), [[4, 12, 9, -1]])
        self.assertEqual((d.root["table"][0, 1], d.root["table"].shape), (12, (1, 4)))
        self.assertEqual(again(d).root["table"], d.root["table"])
        for _ in range(3):
            d.undo()
        self.assertEqual(d.root["table"].tolist(), [[1, 2, 3], [4, 5, 6]])
        for wrong in ([[1, 2, 3, 4]], [1], [[70000]]):
            with self.assertRaises(binc.InvalidOperation):
                d.root.update_array("table", (0, 0), wrong)
        with self.assertRaises(binc.InvalidOperation):
            binc.Array.of("u8", [[1, 2], [3]])

    def test_all_types(self):
        for kind, values in {
            "bool": [True, False],
            "u24": [0, (1 << 24) - 1],
            "i24": [-(1 << 23), 5],
            "u64": [(1 << 64) - 1, 0],
            "f16": [1.5, -2.0],
            "f64": [0.1, float("inf")],
        }.items():
            array = binc.Array.of(kind, values)
            self.assertEqual((array.tolist(), array[1], array[-2]), (values, values[1], values[0]))
        self.assertEqual(binc.Array(binc.U8, 3).tolist(), [0, 0, 0])

    def test_larger_than_the_memory(self):
        d = binc.Document()
        d.root["huge"] = binc.Array("f32", (1 << 40, 4))
        d.root.update_array("huge", (1 << 39, 1), [[1.5]])
        d.root.splice_array("huge", 5, 2, axis=0)
        new = again(d)
        self.assertEqual(new.root["huge"].shape, ((1 << 40) - 2, 4))
        self.assertEqual(new.root["huge"][(1 << 39) - 2, 1], 1.5)
        if packing.zstd:
            self.assertLess(len(new.compact().to_bytes()), 400)
        self.assertEqual(new.compact().root["huge"], new.root["huge"])
        with self.assertRaises(binc.InvalidOperation):
            binc.Array("f32", (1 << 61, 1))

    @unittest.skipUnless(packing.zstd, "needs Zstandard")
    def test_compression(self):
        steps = b"".join((i * 7).to_bytes(4, "big") for i in range(300_000))
        array = binc.Array("u32", (100_000, 3), steps)
        d = binc.Document()
        d.root["steps"] = array
        self.assertLess(len(d.to_bytes()), len(steps) // 100)
        self.assertEqual(again(d).root["steps"], array)
        # A large one is several operations after the history was removed
        d.root.add()
        new = d.compact()
        self.assertEqual(new.root["steps"], array)
        self.assertGreater(new.revision, 5)


class History(unittest.TestCase):
    def test_undo_and_redo(self):
        d = binc.Document()
        node = d.root.add(name="A")
        first = d.to_bytes()
        node.name = "B"
        second = d.to_bytes()
        self.assertTrue(d.undo())
        self.assertEqual((d.to_bytes(), node.name, d.can_redo), (first, "A", True))
        self.assertTrue(d.redo())
        self.assertEqual((d.to_bytes(), node.name), (second, "B"))
        self.assertFalse(d.redo())
        d.undo()
        node.name = "C"
        self.assertFalse(d.can_redo)
        d.undo(), d.undo()
        self.assertFalse(d.undo() or d.can_undo or node.exists)

    def test_snapshots_stay(self):
        d = binc.Document()
        node = d.root.add(name="A")
        d.add_snapshot("v1", author="ann")
        node.name = "B"
        d.undo(), d.undo()
        self.assertFalse(node.exists)
        history = list(d.history())
        self.assertEqual([c.kind for c in history], ["transaction", "snapshot", "transaction"])
        self.assertEqual(d.at(history[1].end).node(1).name, "A")
        d.redo(), d.redo()
        self.assertEqual(node.name, "B")
        self.assertEqual([c.message for c in d.history()], ["", "v1", ""])
        with self.assertRaises(ValueError):
            d.at(1)
        with self.assertRaises(binc.ReadOnly):
            d.at(3).root.name = "x"

    def test_shared(self):
        d = binc.Document()
        d.shared = True
        node = d.root.add(name="A")
        for expected in (False, True):
            data = d.to_bytes()
            d.redo() if expected else d.undo()
            self.assertTrue(d.to_bytes().startswith(data))
            self.assertEqual(node.exists, expected)

    def test_hash_after_undo(self):
        """Another history can have the same length"""
        d = binc.Document()
        d.root.name = "A"
        d.root.name = "B"
        self.assertEqual(d.hash, again(d).hash)
        d.undo()
        d.root.name = "C"
        self.assertEqual(d.hash, again(d).hash)
        d.add_checkpoint()
        self.assertEqual(again(d).root.name, "C")

    def test_compaction(self):
        d = binc.Document()
        for i in range(5):
            with d.transaction(time=i * 1000 + 1000):
                d.root.name = str(i)
        self.assertIsNone(d.compact(0))
        new = d.compact(before=3000)
        self.assertEqual([c.message[:7] for c in new.history()], ["Earlier", "", "", ""])
        while new.undo():
            pass
        self.assertEqual(new.root.name, "1")
        self.assertEqual(len(list(d.compact().history())), 1)

    def test_compaction_with_comments(self):
        """An answer can still be read when what it answers was removed"""
        d = binc.Document()
        node = d.root.add()
        question = node.add_comment("Why?", author="ann")
        node.add_comment("Because", author="bob", answers=question)
        question.remove()
        gone = d.root.add()
        gone.add_comment("Nobody can read this")
        gone.remove()
        new = d.compact()
        [answer] = new.comments
        self.assertEqual((answer.text, answer.answers_to.id), ("Because", question.id))
        self.assertNotIn(b"Nobody", new.to_bytes())

    def test_checkpoints(self):
        d = binc.Document()
        d.root["data"] = bytes(1 << 20)
        with tempfile.TemporaryDirectory() as folder:
            d.save(f"{folder}/a.binc")
            self.assertEqual([c.kind for c in d.history()], ["transaction", "checkpoint"])
            d.root.name = "x"
            data = bytearray(d.to_bytes())
            self.assertEqual(binc.Document.from_bytes(data).hash, d.hash)
            data[5000] = 1
            with self.assertRaisesRegex(binc.DamagedFile, "checkpoint"):
                binc.Document.from_bytes(data)
            d.close()


class Files(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / "a.binc"

    def save(self):
        d = binc.Document()
        self.addCleanup(d.close)
        d.root.name = "A"
        d.save(self.path)
        return d

    def test_saving(self):
        d = self.save()
        inode = os.stat(self.path).st_ino
        d.root.name = "B"
        d.save()
        self.assertEqual((self.path.read_bytes(), os.stat(self.path).st_ino), (d.to_bytes(), inode))
        d.undo()
        d.save()
        self.assertEqual(self.path.read_bytes(), d.to_bytes())
        self.assertEqual(os.listdir(self.folder), ["a.binc"])
        d.save(self.folder / "b.binc")
        self.assertEqual(d.path, os.path.realpath(self.folder / "b.binc"))
        with self.assertRaises(FileExistsError):
            binc.Document().save(self.path)
        with self.assertRaises(ValueError):
            binc.Document().save()

    def test_lock(self):
        d = self.save()
        with self.assertRaises(binc.InUse):
            binc.open(self.path)
        with self.assertRaises(binc.InUse):
            binc.Document().save(self.path, overwrite=True)
        reader = binc.open(self.path, read_only=True)
        with self.assertRaises(binc.ReadOnly):
            reader.root.name = "B"
        with self.assertRaises(binc.ReadOnly):
            reader.save()
        # Also for another program, and after the file was replaced
        d.undo()
        d.root.name = "C"
        d.save()
        code = f"import binc\ntry: binc.open({str(self.path)!r})\nexcept binc.InUse: print('in use')"
        run = subprocess.run([sys.executable, "-c", code], cwd=FOLDER, capture_output=True, text=True, check=True)
        self.assertEqual(run.stdout, "in use\n")
        d.close()
        with binc.open(self.path) as other:
            self.assertEqual(other.root.name, "C")

    def test_lock_while_processes_start(self):
        """They have all open files for a moment, and with them the locks"""
        self.save().close()
        starting = [subprocess.Popen(["true"]) for _ in range(5)]
        for _ in range(300):
            binc.open(self.path).close()
            if len(starting) < 60:
                starting.append(subprocess.Popen(["true"]))
        for process in starting:
            process.wait()

    def test_changes_by_others(self):
        d = self.save()
        data = d.to_bytes()
        self.path.write_bytes(data + ops.SetName(0, "Other").encode())
        d.root.name = "B"
        with self.assertRaises(binc.ChangedOnDisk):
            d.save()
        # Nothing is lost if somebody has deleted the file
        self.path.unlink()
        d.save()
        self.assertEqual(self.path.read_bytes(), d.to_bytes())

    def test_torn(self):
        d = self.save()
        d.close()
        whole = self.path.read_bytes()
        added = ops.Transaction(2, None, 0, "", "").encode() + ops.SetName(0, "B").encode()
        for length in range(1, len(added) + 1):
            self.path.write_bytes(whole + added[:length])
            with binc.open(self.path) as d:
                self.assertEqual((d.is_torn, d.root.name, d.to_bytes()), (True, "A", whole))
                d.root["x"] = 1
                d.save()
            with binc.open(self.path) as d:
                self.assertEqual((d.is_torn, d.root["x"]), (False, 1))

    def test_damaged(self):
        d = self.save()
        d.close()
        data = d.to_bytes() + ops.SetName(5, "B").encode()
        self.path.write_bytes(data)
        with self.assertRaisesRegex(binc.DamagedFile, "operation 2: node 5 doesn't exist"):
            binc.open(self.path)
        with binc.open(self.path, strict=False) as d:
            self.assertEqual((d.root.name, d.problem.operation), ("A", 2))
            for change in (lambda: d.root.add(), d.save, d.undo):
                with self.assertRaises(binc.ReadOnly):
                    change()
            d.save(self.folder / "b.binc")
        self.assertEqual(self.path.read_bytes(), data)
        self.assertEqual(binc.open(self.folder / "b.binc", read_only=True).root.name, "A")

    def test_other_files(self):
        for data, error in (
            (b"", binc.NotBinc),
            (b"bin", binc.NotBinc),
            (b"PK\3\4....", binc.NotBinc),
            (b"binc\0\0\0\2", binc.NewerVersion),
            (b"binc\0\0\0\0", binc.NotBinc),
        ):
            with self.assertRaises(error):
                binc.Document.from_bytes(data)

    def test_newer_version(self):
        d = self.save()
        harmless = d.to_bytes() + frame(170, b"abc")
        self.assertIsNone(binc.Document.from_bytes(harmless).read_only)
        with self.assertRaises(binc.BincError):
            binc.Document.from_bytes(harmless).compact()
        extra = d.to_bytes() + frame(6, varint(0) + string("B") + b"new field")
        with_field = binc.Document.from_bytes(extra)
        with_field.root.add()
        self.assertTrue(with_field.to_bytes().startswith(extra))
        with self.assertRaises(binc.BincError):
            with_field.compact()
        unknown = binc.Document.from_bytes(d.to_bytes() + frame(99, b"abc"))
        self.assertFalse(unknown.is_complete)
        with self.assertRaisesRegex(binc.ReadOnly, "newer version"):
            unknown.root.add()

    def test_newer_operations(self):
        """What can't be read because of an unknown operation is not damaged"""
        name = ops.SetName(5, "a").encode()
        start = self.save().to_bytes()
        # An unknown edit, and a name for a node that it may have added
        data = start + frame(50, b"") + name
        with self.assertRaisesRegex(binc.NewerVersion, "newer version .* operation 3 .*node 5 doesn't exist"):
            binc.Document.from_bytes(data)
        self.path = self.folder / "newer.binc"
        self.path.write_bytes(data)
        with binc.open(self.path, strict=False) as d:
            self.assertEqual((d.revision, d.is_complete, d.problem.operation, d.problem.is_newer), (2, False, 3, True))
            self.assertIn("problem invalid 3\n", dump_info(d))
            for change in (d.root.add, d.save):
                with self.assertRaisesRegex(binc.ReadOnly, "newer version"):
                    change()
        # The first one changes no node, and the others can't be read in any version
        wrong = ops.SpliceText(0, 0, 0, 0, 0, b"a").encode()[:-1] + b"\xff"
        for operations in (frame(180, b"") + name, frame(50, b"") + name[:-1] + b"\xff", frame(50, b"") + wrong):
            with self.assertRaisesRegex(binc.DamagedFile, "^operation 3"):
                binc.Document.from_bytes(start + operations)

    def test_sources(self):
        people = binc.Document()
        ann = people.root.add("binc.person", name="Ann Miller")
        people.assign_id()
        (self.folder / "food & more").mkdir()
        people.save(self.folder / "food & more/people.binc")
        self.addCleanup(people.close)
        d = self.save()
        source = d.add_source(people.id, "People", "food%20&%20more/people.binc")
        d.root["cook"] = binc.Reference(ann.id, source, ann.name)
        self.assertIsNone(d.follow(d.root["cook"]))
        opened = d.open_source(source)
        self.assertEqual(opened.node(d.root["cook"].node).name, "Ann Miller")
        self.assertEqual(d.add_source(people.id, "People", "gone.binc"), source)
        self.assertIsNone(d.open_source(source))
        d.add_source(people.id, "People", "https://example.com/people.binc")
        self.assertIsNone(d.open_source(source))
        # A file at the address that is another document
        people.assign_id(new=True)
        people.save()
        d.add_source(UUID(int=5), "People", "food%20&%20more/people.binc")
        self.assertIsNone(d.open_source(2))
        for address in ("../x.binc", "/etc/hosts", "file:///etc/hosts"):
            d.add_source(UUID(int=5), "", address)
            with self.assertRaises(PermissionError):
                d.open_source(2)
        with self.assertRaises(binc.InvalidOperation):
            d.root["cook"] = binc.Reference(1, 9)

    def test_command(self):
        d = self.save()
        d.add_snapshot("v1", author="ann", time=0)
        d.save()

        def run(*arguments):
            command = [sys.executable, "-m", "binc", *map(str, arguments)]
            return subprocess.run(command, cwd=FOLDER, capture_output=True, encoding="utf-8")

        self.assertEqual(run("tree", self.path).stdout, 'node 0 name "A"\n')
        self.assertIn("revision 2\n", run("info", self.path).stdout)
        self.assertEqual(run("log", self.path).stdout, '1 transaction 1 operations\n2 snapshot by "ann" "v1"\n')
        self.assertIn("No such file", run("tree", "nothing").stderr)
        self.assertEqual(run("tree").returncode, 1)


class Times(unittest.TestCase):
    def test_both_ways(self):
        for value in (
            datetime(2027, 1, 11, 18, 0, 0, 5000, tzinfo=UTC),
            datetime(1, 1, 1),
            datetime(9999, 12, 31, 23, 59, 59, 999000),
            date(1, 1, 1),
            timedelta(days=-3, milliseconds=5),
        ):
            self.assertEqual(binc.Time.of(value).to_python(), value)
        clock = binc.Time.clock(datetime(2027, 1, 11, 18), "Europe/Berlin")
        self.assertEqual(clock.to_python(), datetime(2027, 1, 11, 17, tzinfo=UTC))
        self.assertEqual(clock, binc.Time(2, 1799690400000, "Europe/Berlin"))
        with self.assertRaises(ValueError):
            binc.Time.clock(datetime(2027, 1, 11), "Nowhere/At all").to_python()
        with self.assertRaises(ValueError):
            binc.Time(77, 1).to_python()

    def test_rules(self):
        for wrong in ((1, 0, "Europe/Berlin"), (3, 2932897), (4, 0), (1, -62135596800001)):
            with self.assertRaises(binc.InvalidOperation):
                binc.Time(*wrong)
        with self.assertRaises(ValueError):
            binc.Time.moment(datetime(2027, 1, 1))
        summer = timezone(timedelta(hours=2))
        self.assertEqual(binc.Time.moment(datetime(1970, 1, 1, 2, tzinfo=summer)).value, 0)

    def test_text(self):
        """As the tools of binc-rs show it"""
        for time, text in (
            (binc.Time.clock(datetime(2027, 1, 11, 18), "Europe/Berlin"), "2027-01-11T18:00:00[Europe/Berlin]"),
            (binc.Time(1, 1500), "1970-01-01T00:00:01.5Z"),
            (binc.Time(2, -1), "1969-12-31T23:59:59.999"),
            (binc.Time.every_year(5, 1), "--05-01"),
            (binc.Time.day(date(27, 3, 20)), "0027-03-20"),
            (binc.Time.length(timedelta(minutes=90)), "PT1H30M"),
            (binc.Time(5, -500), "-PT0.5S"),
            (binc.Time(5, 10_000), "PT10S"),
            (binc.Time(5, 0), "PT0S"),
            (binc.Time.days(2), "P2D"),
            (binc.Time(9, 5, "x"), "kind 9: 5[x]"),
        ):
            self.assertEqual(str(time), text)


class Hash(unittest.TestCase):
    def test_known(self):
        """From the test vectors of BLAKE3, whose input is 0, 1, … 250, 0, 1 …"""
        data = bytes(range(251)) * 420
        for length, expected in {
            0: "af1349b9f5f9a1a6a0404dea36dcc9499bcb25c9adc112b7cc9a93cae41f3262",
            1: "2d3adedff11b61f14c886e35afa036736dcd87a74d27b5c1510225d0f592e213",
            1024: "42214739f095a406f3fc83deb889744ac00df831c10daa55189b5d121c855af7",
            1025: "d00278ae47eb27b34faecf67b4fe263f82d5412916c1ffd97c8cb7fb814b8444",
            102400: "bc3e3d41a1146b069abffad3c0d44860cf664390afce4d9661f7902e7943e085",
        }.items():
            self.assertEqual(hashing.blake3(data[:length]).hex(), expected)


if __name__ == "__main__":
    unittest.main()
