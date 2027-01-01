# pbinc

Read and write files in the [binc format](https://github.com/kurasu/binc) with Python. A document is a tree of nodes, and its file
has the whole history of it.

It supports the drafts of binc v1.1 and v1.2:

- nodes, types, names, attributes and tags
- numbers, texts, times, images, and arrays with any number of dimensions
- transactions, undo and redo, snapshots, earlier states, and removing old history
- comments, and references to nodes in other documents
- units of numbers and arrays, and exact numbers
- texts with formats (v1.2)

It needs Python 3.11 or newer and nothing else, except for compressed arrays, which need `backports.zstd` before Python 3.14. With the
package `blake3`, large files with checkpoints open faster.

It is not a client for servers, and knows nothing about the types that applications share, such as `binc.event`. References to
large media, which v1.2 is going to have, are not decided yet.

## Save variables to look at them later

Instead of printing what a program does, and reading numbers out of that text again:

```python
import binc

def train():
    weights = [[0.0, 0.5], [1.0, 1.5]]
    for step in range(3):
        loss = 1 / (step + 1)
        binc.save("debug.binc", step=step, loss=loss, weights=weights)

train()
with binc.open("debug.binc", read_only=True) as document:
    print([entry["loss"] for entry in document.find(type="saved")])  # [1.0, 0.5, 0.3333333333333333]
```

Each call adds an entry with the time and the line of the program, and the file is complete after it. Anything can be saved: arrays of
NumPy and tensors of PyTorch with their type and shape, dictionaries, lists and objects as nodes, and everything else as its `repr`.
`binc.save("debug.binc", "after the first step", **locals())` saves all variables of a function, with a label.

Look at the file with the explorer, or with `binc tree debug.binc`, also while the program runs. To start again, delete it. What is in
the file is in [saving-variables.md](https://github.com/kurasu/binc-rs/blob/main/docs/saving-variables.md), and the same in all languages.

## Documents

```python
import binc

document = binc.Document()
shopping = document.root.add("list", name="Shopping")
milk = shopping.add("item", name="Milk", attributes={"amount": 2, "done": False})
bread = shopping.add("item", name="Bread", tags=["urgent"])

milk["done"] = True
bread.move(shopping, index=0)
print([item.name for item in shopping.children])  # ['Bread', 'Milk']

document.save("shopping.binc")
document.close()
```

A file that is open can't be opened by another program that uses this library or binc-rs, except with `read_only=True`:

```python
with binc.open("shopping.binc") as document:
    for item in document.find(type="item"):
        print(item.name, item.get("amount"))
    document.save()
```

`save` only adds to the file if it can. It never overwrites changes that others have made (`ChangedOnDisk`), or a damaged file. If a
program was interrupted while it saved, the incomplete transaction at the end is dropped, and `is_torn` is true. `strict=False` opens
as much of a damaged file as possible, and `problem` says what is wrong with it.

## Transactions and history

Each edit is a transaction, unless you group them. If something fails in it, the whole transaction is taken back.

```python
document = binc.Document()
with document.transaction("Plan the trip", author="Ann"):
    trip = document.root.add("trip", name="Lisbon")
    trip.add("day", name="Monday")

document.add_snapshot("Version 1")
trip.name = "Porto"
document.undo()
print(trip.name)  # Lisbon

for change in document.history():
    print(change.kind, change.message, change.end)

first = next(document.history())
print(document.at(first.end).root.children[0].name)  # Lisbon
```

Undo removes the transaction from the history. If a snapshot comes after it, or `document.shared` is set, it adds edits
that reverse it instead. Set `shared` if others have a copy of the document.

`document.compact()` returns a copy without the history, and `compact(before=time)` keeps what is newer than that.

## Values

| Python | In the file |
|---|---|
| `str`, `bool`, `bytes`, `uuid.UUID` | the same |
| `int`, `float` | 64 bits, or the type that the attribute has already, if the number fits |
| `binc.U8` … `binc.I64`, also `U24` and `I24`, `binc.F32`, `binc.F64` | that type |
| `datetime` with a time zone | a moment |
| `datetime` without one, `date`, `timedelta` | a time on the clock, a day, a length |
| `binc.Time`, `binc.Image`, `binc.Array`, `binc.Text`, `binc.Reference` | the same |
| a node of the same document | a reference to it |

```python
from datetime import date

node = binc.Document().root
node["day"] = date(2027, 3, 20)
node["volume"] = binc.U8(200)
node["volume"] += 5
print(node["day"], repr(node["volume"]))  # 2027-03-20 U8(205)
print(node["day"].to_python() == date(2027, 3, 20))  # True
```

Numbers are ordinary `int` and `float` objects otherwise. Values never change: to change an attribute, set it, or use the methods
below, which only store the difference.

A number or an array can have a unit, which stays when the value changes: a code of [UCUM](https://ucum.org), or of a currency.

```python
node.set("weight", 82.5, "kg")
print(node["weight"], node.unit("weight"))  # 82.5 kg
```

A `Decimal` is exact, such as an amount of money. It is stored as a whole number, and the unit says how many digits are behind the
point, so every other program shows it correctly.

```python
from decimal import Decimal

node.set("price", Decimal("19.99"), "EUR")
node["price"] += Decimal("0.01")
print(node["price"], node.unit("price"))  # 20.00 EUR
print(node.stored("price"), node.digits("price"))  # 2000 2
```

## Arrays

```python
node["pixels"] = binc.Array("u8", (1080, 1920, 3))
node.update_array("pixels", (10, 20, 0), [[[255, 0, 0], [0, 255, 0]]])
node.splice_array("pixels", 0, remove=5)
print(node["pixels"].shape, node["pixels"][5, 20, 0])  # (1075, 1920, 3) 255
```

`splice_array` removes and inserts rows, or whatever is on the given `axis`. `tobytes()` has all elements in the byte order of the file
(big-endian), and `Array(kind, shape, data)` takes them like that. Parts that are only zeros need no memory.

## Texts

```python
paragraph = document.root.add("paragraph")
paragraph.set_spans("text", [("The ", {}), ("quick", {"strong": True}), (" fox", {})])
paragraph.splice_text("text", 9, 0, " brown", formats=None)
paragraph.format_text("text", 0, 3, "link", "https://example.com")
print(paragraph["text"])  # The quick brown fox
print(paragraph.spans("text"))

with document.transaction():
    second = document.root.add("paragraph", index=paragraph.index + 1)
    paragraph.move_text("text", 9, 10, second, "text")
```

New characters get the formats of what is before them, or with `formats` those of what comes `"after"`, or none (`None`).
Positions count the characters of Python. Strings and names can be edited in the same way, with `binc.NAME` for the name of a
node. If you join two paragraphs, move the text of the second one before you remove it.

## Comments and other documents

```python
question = trip.add_comment("Which hotel?", author="Ann")
trip.add_comment("The one near the station", author="Ben", answers=question)
question.resolve()

people = binc.Document()
ann = people.root.add("person", name="Ann")
people.assign_id()
people.save("people.binc")

document.save("trips.binc")
source = document.add_source(people.id, "People", "people.binc")
trip["guide"] = binc.Reference(ann.id, source, "Ann")
print(document.open_source(source).node(trip["guide"].node).name)  # Ann
```

`open_source` only opens files in the folder of the document and below it, unless you set `allow_outside`, because the address comes
from the document. It returns `None` if the file isn't there or is another document.

## Unknown operations

A file can have operations of a newer version. If they may have changed the nodes, the document can be read, but not edited
(`read_only` says why). They always stay in the file.

## Command line

```
python3 -m binc tree|info|log <file>
```

## Tests

```
python3 -m unittest
```

`tests/test_vectors.py` reads the conformance files of binc-rs, from `../binc-rs` or the folder in `BINC_VECTORS`.
`tests/test_random.py` makes random edits. More of them, after a change: `BINC_SEEDS=5000 python3 -m unittest tests.test_random`.
