"""The examples in the README, which are one program, and the tour"""

import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class Readme(unittest.TestCase):
    def test_examples(self):
        text = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
        code = "\n".join(re.findall(r"```python\n(.*?)```", text, re.S))
        output, names = io.StringIO(), {}
        folder = os.getcwd()
        with tempfile.TemporaryDirectory() as temporary:
            os.chdir(temporary)
            try:
                with contextlib.redirect_stdout(output):
                    exec(compile(code, "README.md", "exec"), names)
                names["document"].close()
                names["people"].close()
            finally:
                os.chdir(folder)
        lines = output.getvalue().splitlines()
        expected = re.findall(r"^print\(.*\)  # (.*)$", code, re.M)
        self.assertGreater(len(expected), 7)
        for line in expected:
            self.assertIn(line, lines)

    def test_tour(self):
        folder = Path(__file__).parents[1]
        with tempfile.TemporaryDirectory() as temporary:
            command = [sys.executable, "examples/tour.py", f"{temporary}/tour.binc"]
            environment = os.environ | {"PYTHONPATH": str(folder)}
            run = subprocess.run(command, cwd=folder, env=environment, capture_output=True, text=True, check=True)
        self.assertEqual(run.stdout, (folder / "examples/tour.txt").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
