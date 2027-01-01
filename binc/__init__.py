"""Documents in the binc format: trees of nodes with their whole history in one file.

    import binc

    with binc.open("shopping.binc") as document:
        for item in document.find(type="item"):
            print(item.name, item.get("amount"))
"""

from .arrays import Array
from .document import Change, Document, Problem
from .errors import (
    BincError,
    ChangedOnDisk,
    DamagedFile,
    InUse,
    InvalidOperation,
    MissingLibrary,
    NewerVersion,
    NotBinc,
    ReadOnly,
    TooLarge,
)
from .nodes import NAME, Comment, Node
from .numbers import F32, F64, I8, I16, I24, I32, I64, U8, U16, U24, U32, U64
from .saving import save
from .state import Source
from .texts import Text
from .times import Time, now
from .values import Image, Reference

open = Document.open

__version__ = "0.1.0"
__all__ = """
    Array BincError Change ChangedOnDisk Comment DamagedFile Document F32 F64 I16 I24 I32 I64 I8 Image InUse InvalidOperation
    MissingLibrary NAME NewerVersion Node NotBinc Problem ReadOnly Reference Source Text Time TooLarge U16 U24 U32 U64 U8 now open save
""".split()
