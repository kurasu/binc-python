import enum
import multiprocessing
import os
import tempfile
import threading
import unittest
import uuid
import warnings
from dataclasses import dataclass
from datetime import UTC, date, datetime

import binc
from binc import saving

try:
    import numpy
except ImportError:
    numpy = None


@dataclass
class Point:
    x: float
    y: float


class Plain:
    __slots__ = ("a", "__dict__")

    def __init__(self):
        self.a, self.b = 1, [1, "x"]


class Broken:
    def __repr__(self):
        raise ValueError


class Color(enum.Enum):
    RED = 1


def save_many(path, number):
    for i in range(20):
        binc.save(path, process=number, i=i)


class SavingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(saving._writers.clear)
        self.path = os.path.join(folder.name, "debug.binc")

    def entries(self, path=None):
        with binc.open(path or self.path, read_only=True) as document:
            self.assertEqual(document.type, saving.DOCUMENT_TYPE)
            return list(document.root.children)

    def save(self, **variables):
        binc.save(self.path, **variables)
        return self.entries()[-1]

    def test_simple_values(self):
        id = uuid.uuid4()
        moment = datetime(2027, 1, 1, 12, tzinfo=UTC)
        entry = self.save(
            n=1, big=1 << 63, huge=1 << 70, x=0.5, yes=True, text="ä", data=b"12", id=id, day=date(2027, 1, 1), moment=moment, color=Color.RED
        )
        self.assertEqual(entry.type, "saved")
        self.assertEqual(entry.name, "SavingTest.save")
        self.assertRegex(entry["saved.place"], r"^test_saving.py:\d+$")
        self.assertLess(abs((entry["saved.time"].to_python() - datetime.now(UTC)).total_seconds()), 60)
        self.assertEqual([entry[n] for n in ("n", "big", "x", "yes", "text", "data", "id")], [1, 1 << 63, 0.5, True, "ä", b"12", id])
        self.assertEqual(entry["huge"], str(1 << 70))
        self.assertEqual(entry["day"].to_python(), date(2027, 1, 1))
        self.assertEqual(entry["moment"].to_python(), moment)
        self.assertEqual(entry["color"], "Color.RED")

    def test_lists_of_numbers_are_arrays(self):
        entry = self.save(a=[1, 2], b=[[1, 2.5], [3, 4]], c=(True, False), d=range(3), e=[1 << 63], f=[[1], [2, 3]], g=[1, True])
        self.assertEqual(entry["a"], binc.Array.of("i64", [1, 2]))
        self.assertEqual(entry["b"], binc.Array.of("f64", [[1, 2.5], [3, 4]]))
        self.assertEqual(entry["c"].kind, "bool")
        self.assertEqual(entry["d"].tolist(), [0, 1, 2])
        self.assertEqual(entry["e"].kind, "u64")
        self.assertEqual([n.name for n in entry.children], ["f", "g"])
        self.assertEqual([n["value"].tolist() for n in entry.children[0].children], [[1], [2, 3]])

    def test_what_has_parts(self):
        many = {i: i * i for i in range(200)}
        value = {"a": 1, "list": ["x", None, Point(1, 2)], "": 5}
        entry = self.save(value=value, many=many, point=Point(1, 2), plain=Plain(), empty=[], nothing=None)
        value, many, point, plain, empty, nothing = entry.children
        self.assertEqual([(n.name, n.type) for n in value.children], [("a", "item"), ("list", "list"), ("", "item")])
        self.assertEqual([n.type for n in value.children[1].children], ["item", "None", "Point"])
        self.assertEqual((len(many.children), many.children[7].name, many.children[7]["value"]), (200, "7", 49))
        self.assertEqual((point.type, point["x"], point["y"]), ("Point", 1, 2))
        self.assertEqual((plain["a"], plain.children[0].name), (1, "b"))
        self.assertEqual((empty.type, len(empty.children)), ("list", 0))
        self.assertEqual(nothing.type, "None")

    def test_cycles_and_what_is_too_much(self):
        loop = {"a": 1}
        loop["loop"] = loop
        deep = []
        for _ in range(1000):
            deep = [deep]
        entry = self.save(loop=loop, deep=deep, many=["x"] * 20_000, after=[None])
        loop, deep, many, after = entry.children
        self.assertEqual(loop.children[0]["same"].node, loop.id)
        for _ in range(saving.DEEPEST):
            deep = deep.children[0]
        self.assertEqual((deep.type, len(deep.children)), ("more", 0))
        self.assertEqual(many.children[-1].type, "more")
        self.assertEqual(after.type, "more")
        self.assertLess(len(many.children), saving.MOST_NODES + 2)

    def test_everything_can_be_saved(self):
        entry = self.save(broken=Broken(), function=len, error=ValueError("x"), module=os, kind=Point, letter="a\udcff", own=self)
        self.assertEqual(entry["letter"], "a?")
        values = {n.name: n.get("value") for n in entry.children}
        self.assertEqual(values["broken"], "<Broken, and repr failed: ValueError>")
        self.assertEqual(values["error"], "ValueError('x')")

    def test_adds_to_the_file(self):
        for i in range(3):
            binc.save(self.path, f"step {i}", i=i)
        saving._writers.clear()  # As in another run of the program
        binc.save(self.path, "again", i=3, new="x")
        entries = self.entries()
        self.assertEqual([e.name for e in entries], ["step 0", "step 1", "step 2", "again"])
        self.assertEqual([e["i"] for e in entries], [0, 1, 2, 3])
        with binc.open(self.path) as document:
            self.assertEqual(len(document.attributes), 5)
            document.root.children[0].remove()
            document.save()
        binc.save(self.path, "after an edit")
        self.assertEqual([e.name for e in self.entries()], ["step 1", "step 2", "again", "after an edit"])
        os.remove(self.path)
        binc.save(self.path, "new")
        self.assertEqual([e.name for e in self.entries()], ["new"])

    def test_an_interrupted_program(self):
        binc.save(self.path, a=1)
        binc.save(self.path, a=2)
        data = open(self.path, "rb").read()
        with open(self.path, "wb") as f:
            f.write(data[:-3])
        binc.save(self.path, a=3)
        self.assertEqual([e["a"] for e in self.entries()], [1, 3])
        for length in (3, 8, 40):  # Interrupted in the very first call
            with open(self.path, "wb") as f:
                f.write(data[:length])
            binc.save(self.path, a=4)
            self.assertEqual([e["a"] for e in self.entries()], [4])

    def test_never_changes_other_files(self):
        with binc.Document() as document:
            document.root.add("list")
            document.save(self.path)
        before = open(self.path, "rb").read()
        with self.assertRaises(binc.BincError):
            binc.save(self.path, a=1)
        self.assertEqual(open(self.path, "rb").read(), before)
        with open(self.path, "w") as f:
            f.write("something else")
        with self.assertRaises(binc.NotBinc):
            binc.save(self.path, a=1)
        self.assertEqual(open(self.path).read(), "something else")

    def test_a_file_that_is_open_elsewhere(self):
        binc.save(self.path, a=1)
        wait, saving.WAIT = saving.WAIT, 0.05
        self.addCleanup(setattr, saving, "WAIT", wait)
        with binc.open(self.path), warnings.catch_warnings(record=True) as found:
            warnings.simplefilter("always")
            binc.save(self.path, a=2)
            binc.save(self.path, a=3)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].filename, __file__)
        self.assertEqual([e["a"] for e in self.entries(self.path.replace(".binc", " 2.binc"))], [2, 3])

    def test_threads_and_processes(self):
        threads = [threading.Thread(target=save_many, args=(self.path, n)) for n in range(4)]
        context = multiprocessing.get_context("spawn")
        processes = [context.Process(target=save_many, args=(self.path, n)) for n in range(4, 6)]
        for worker in threads + processes:
            worker.start()
        for worker in threads + processes:
            worker.join()
        entries = self.entries()
        self.assertEqual(len(entries), 120)
        for number in range(6):
            self.assertEqual([e["i"] for e in entries if e["process"] == number], list(range(20)))

    @unittest.skipUnless(numpy, "needs NumPy")
    def test_numpy(self):
        table = numpy.arange(12, dtype="f4").reshape(3, 4)
        parts = numpy.array([(1, 2.5)], dtype=[("a", "i4"), ("b", "f8")])
        entry = self.save(
            table=table, other=table.T, part=table[:, ::2], big_endian=numpy.arange(3, dtype=">i2"), half=numpy.ones(2, "f2"),
            yes=numpy.array([True]), number=numpy.float32(0.5), small=numpy.int8(-3), float=numpy.float64(0.1), day=numpy.datetime64("2027-01-01"),
            empty=numpy.zeros((0, 3)), parts=parts, complex=numpy.array([1 + 2j]), texts=numpy.array(["a", "b"]),
        )  # fmt: skip
        self.assertEqual(entry["table"], binc.Array.of("f32", table.tolist()))
        self.assertEqual(entry["other"].tolist(), table.T.tolist())
        self.assertEqual(entry["part"].tolist(), table[:, ::2].tolist())
        self.assertEqual((entry["big_endian"].kind, entry["big_endian"].tolist()), ("i16", [0, 1, 2]))
        self.assertEqual((entry["half"].kind, entry["yes"].kind), ("f16", "bool"))
        self.assertEqual((type(entry["number"]), type(entry["small"]), type(entry["float"])), (binc.F32, binc.I8, binc.F64))
        self.assertEqual(entry["day"].to_python(), date(2027, 1, 1))
        self.assertEqual(entry["empty"].shape, (0, 3))
        parts, complex, texts = entry.children
        self.assertEqual((parts["a"].kind, parts["b"].kind), ("i32", "f64"))
        self.assertEqual((complex["real"].tolist(), complex["imag"].tolist()), ([1], [2]))
        self.assertEqual([n["value"] for n in texts.children], ["a", "b"])


if __name__ == "__main__":
    unittest.main()
