"""Look at a file: `python3 -m binc tree|info|log <file>`, or `copy <file> <output>`"""

import sys

from .document import Document
from .dump import dump_info, dump_tree, quote
from .errors import BincError
from .times import Time


def _log(document):
    for change in document.history():
        time = f" {Time(Time.MOMENT, change.time)}" if change.time else ""
        author = f" by {quote(change.author)}" if change.author else ""
        message = f" {quote(change.message)}" if change.message else ""
        count = "" if change.kind != "transaction" else f" {len(change.operations)} operations"
        yield f"{change.end} {change.kind}{time}{author}{message}{count}\n"


def main(arguments):
    if len(arguments) != (3 if arguments[:1] == ["copy"] else 2):
        sys.exit(__doc__)
    command, path = arguments[:2]
    try:
        with open(path, "rb") as f:
            document = Document.from_bytes(f.read(), strict=False)
    except (BincError, OSError) as e:
        sys.exit(f"{path}: {e}")
    if command == "copy":
        with open(arguments[2], "wb") as f:
            f.write(document.to_bytes())
        return
    show = {"tree": dump_tree, "info": dump_info, "log": lambda d: "".join(_log(d))}.get(command)
    if not show:
        sys.exit(__doc__)
    sys.stdout.buffer.write(show(document).encode("utf-8"))


if __name__ == "__main__":
    main(sys.argv[1:])
