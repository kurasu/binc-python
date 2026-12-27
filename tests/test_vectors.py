"""The conformance tests of binc, which are in the repository `binc-rs`, next to this one or at the path in `BINC_VECTORS`"""

import os
import unittest
from pathlib import Path

import binc
from binc import packing
from binc.dump import dump_info, dump_tree
from binc.encoding import Reader, read_frame
from binc.operations import READ, UnknownOperation, read_operation

DEFAULT = Path(__file__).parents[2] / "binc-rs/conformance/vectors"
VECTORS = Path(os.environ.get("BINC_VECTORS", DEFAULT))


@unittest.skipUnless(VECTORS.is_dir(), "the vectors are not there")
class Vectors(unittest.TestCase):
    def files(self):
        for path in sorted(VECTORS.glob("*/*.binc")):
            with self.subTest(f"{path.parent.name}/{path.stem}"):
                try:
                    yield path, binc.Document.from_bytes(path.read_bytes(), strict=False)
                except binc.MissingLibrary:
                    self.assertIsNone(packing.zstd)

    def test_reading(self):
        count = 0
        for path, document in self.files():
            self.assertEqual(dump_tree(document), path.with_suffix(".tree").read_text("utf-8"))
            self.assertEqual(dump_info(document), path.with_suffix(".info").read_text("utf-8"))
            self.assertTrue(path.read_bytes().startswith(document.to_bytes()))
            count += 1
        self.assertGreater(count, 150)

    def test_writing(self):
        """What is read and written again are the same bytes, or at least the same operation"""
        same = other = 0
        for _, document in self.files():
            data, position = document.to_bytes(), 8
            while position < len(data):
                number, start, end = read_frame(data, position)
                operation = read_operation(number, Reader(data, start, end))
                written = operation.encode()
                if written == data[position:end]:
                    same += 1
                else:
                    other += 1
                    number, start, stop = read_frame(written, 0)
                    again = read_operation(number, Reader(written, start, stop))
                    self.assertEqual(again.encode(), written)
                position = end
        self.assertGreater(same, 20 * other)

    def test_all_operations_are_known(self):
        expected = {*range(1, 11), 20, 24, 25, 33, *range(66, 77), *range(78, 91), *range(160, 168)}
        self.assertEqual(set(READ), expected)
        self.assertIsInstance(read_operation(77, Reader(b"")), UnknownOperation)


if __name__ == "__main__":
    unittest.main()
