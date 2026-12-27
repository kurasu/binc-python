"""A short tour. The libraries for other languages have the same one, with the same output."""

import sys
from datetime import UTC, date, datetime

import binc

path = sys.argv[1]
noon = datetime(2027, 1, 11, 12, tzinfo=UTC)

# 1. A document is a tree of nodes
document = binc.Document()
shopping = document.root.add("list", name="Shopping")
milk = shopping.add("item", name="Milk", attributes={"amount": 2, "done": False})
bread = shopping.add("item", name="Bread", tags=["urgent"])
milk["done"] = True
bread.move(shopping, index=0)
for item in shopping.children:
    print(item.name, item.get("amount", 1), "done" if item.get("done") else "open")

# 2. Transactions, undo and earlier states
with document.transaction("Plan the trip", author="Ann", time=noon):
    trip = document.root.add("trip", name="Lisbon")
    trip["start"] = date(2027, 3, 20)
    trip["budget"] = binc.U16(800)
document.add_snapshot("Version 1", time=noon)
version_1 = document.revision
trip.name = "Porto"
print(trip.name, trip["start"], trip["budget"])
print(document.at(version_1).node(trip.id).name)
document.undo()
print(trip.name)
for change in document.history():
    if change.message:
        print(change.kind, change.message, change.author or "nobody")

# 3. If something fails, nothing has happened
try:
    with document.transaction():
        trip.name = "Madrid"
        document.node(99).name = "Nobody"
except binc.InvalidOperation as error:
    print(error)
print(trip.name)

# 4. Texts with formats, where only the difference is stored
note = trip.add("paragraph")
note.set_spans("text", [("Take the ", {}), ("train", {"strong": True}), (" there", {})])
note.splice_text("text", 9, 0, "night ", formats="after")
note.format_text("text", 0, 4, "link", "https://example.com")
for characters, formats in note.spans("text"):
    print(f'"{characters}"', *sorted(formats))

# 5. Arrays with any number of dimensions
photo = trip.add("photo")
photo["pixels"] = binc.Array("u8", (1080, 1920, 3))
photo.update_array("pixels", (10, 20, 0), [[[255, 128, 0]]])
photo.splice_array("pixels", 0, remove=5)
print(*photo["pixels"].shape, photo["pixels"][5, 20, 1])

# 6. Comments
question = trip.add_comment("Which hotel?", author="Ann", time=noon)
trip.add_comment("The one near the station", author="Ben", time=noon, answers=question)
question.resolve()
for comment in trip.comments:
    print(comment.author, comment.text, "resolved" if comment.is_resolved else "open")

# 7. Files, which can't be open twice
document.save(path, overwrite=True)
try:
    binc.open(path)
except binc.InUse:
    print("in use")
document.close()
with binc.open(path) as document:
    print(*[node.name for node in document.find(type="item")])
