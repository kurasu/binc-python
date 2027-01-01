"""Everything that this library raises by itself"""


class BincError(Exception):
    """The class of all errors here"""


class InvalidOperation(BincError, ValueError):
    """An edit, or an operation in a file, that isn't possible"""


class NotBinc(BincError):
    """The data is not a binc file"""


class NewerVersion(BincError):
    """The file has a version that this library doesn't know, or operations that it would need to read the others.
    `binc.open(path, strict=False)` opens what is before those others."""


class DamagedFile(BincError):
    """The file has an operation that is not valid, or a checkpoint that doesn't match. `binc.open(path, strict=False)`
    opens it anyway."""

    def __init__(self, problem):
        super().__init__(str(problem))
        self.problem = problem


class ReadOnly(BincError):
    """The document can't be changed. The message says why."""


class InUse(BincError):
    """Another program has the file open"""


class ChangedOnDisk(BincError):
    """Another program has changed the file since it was opened"""


class TooLarge(BincError):
    """An array is valid, but this library can't handle it"""


class MissingLibrary(BincError):
    """This version of Python has no Zstandard, and the document needs it"""
