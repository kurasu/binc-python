"""Files on the disk. Other programs, such as binc-rs, lock and change them in the same way."""

import contextlib
import hashlib
import os

from .errors import ChangedOnDisk, InUse

try:
    import fcntl
except ImportError:
    fcntl = None


def _lock(file):
    if fcntl:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise InUse(f"{file.name} is open in another program") from None
        except OSError:
            pass  # Not every file system has locks
    else:
        import msvcrt

        file.seek(0)
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1 << 30)
        except OSError:
            raise InUse(f"{file.name} is open in another program") from None


def _close(file):
    """Closing alone is not enough: a process that was just started may still have the file for a moment, and with it the lock"""
    if fcntl:
        with contextlib.suppress(OSError):
            fcntl.flock(file, fcntl.LOCK_UN)
    file.close()


def _sync(file):
    """Return when everything is on the disk"""
    file.flush()
    if hasattr(fcntl, "F_FULLFSYNC"):
        with contextlib.suppress(OSError):
            fcntl.fcntl(file, fcntl.F_FULLFSYNC)
            return
    os.fsync(file.fileno())


class OpenFile:
    """A file that is locked until `close`, so that only one program writes to it"""

    def __init__(self, path, file):
        self.path = path
        self._file = file
        self._known = None  # The hash of what is in the file, as far as this program knows

    @classmethod
    def open(cls, path):
        path = os.path.realpath(path)
        file = open(path, "r+b", buffering=0)
        try:
            _lock(file)
            self = cls(path, file)
            data = self._read()
        except BaseException:
            file.close()
            raise
        self._known = hashlib.sha256(data).digest()
        return self, data

    @classmethod
    def create(cls, path, data, overwrite):
        """Make a file, or replace one"""
        path = os.path.realpath(path)
        old = None
        if os.path.exists(path):
            if not overwrite:
                raise FileExistsError(f"{path} exists already")
            old = open(path, "r+b", buffering=0)
        try:
            if old:
                _lock(old)
            self = cls(path, None)
            self._replace(data, old)
        finally:
            if old:
                _close(old)
        return self

    def _read(self):
        self._file.seek(0)
        return self._file.read()

    def _lock_again(self):
        """If another program has replaced the file, then the lock is for the old one"""
        try:
            current = os.stat(self.path)
        except FileNotFoundError:
            return False
        if not os.path.samestat(current, os.fstat(self._file.fileno())):
            file = open(self.path, "r+b", buffering=0)
            try:
                _lock(file)
            except BaseException:
                file.close()
                raise
            _close(self._file)
            self._file = file
        return True

    def save(self, data):
        """Usually, something was added, and only that is written then"""
        if not self._lock_again():
            return self._replace(data, None)  # Somebody has deleted or moved it
        old = self._read()
        if hashlib.sha256(old).digest() != self._known:
            raise ChangedOnDisk(f"another program has changed {self.path}")
        if not data.startswith(old):
            return self._replace(data, self._file)
        if len(data) > len(old):
            try:
                self._file.seek(len(old))
                rest = memoryview(data)[len(old) :]
                while rest:
                    rest = rest[self._file.write(rest) :]
                _sync(self._file)
            except OSError:
                # The disk may be full. Leave the file as it was.
                with contextlib.suppress(OSError):
                    self._file.truncate(len(old))
                raise
            finally:
                rest = None
            self._known = hashlib.sha256(data).digest()

    def _replace(self, data, old):
        """Write a file next to it, and exchange them. So there is a complete one at any time."""
        folder, name = os.path.split(self.path)
        temporary = os.path.join(folder, f".{name}.{os.getpid()}.tmp")
        with contextlib.suppress(FileNotFoundError):
            os.remove(temporary)
        file = open(temporary, "x+b", buffering=0)
        try:
            rest = memoryview(data)
            while rest:
                rest = rest[file.write(rest) :]
            if old:
                os.chmod(temporary, os.fstat(old.fileno()).st_mode & 0o7777)
            _sync(file)
            _lock(file)
            os.replace(temporary, self.path)
        except BaseException:
            file.close()
            with contextlib.suppress(OSError):
                os.remove(temporary)
            raise
        if fcntl:
            with contextlib.suppress(OSError):
                descriptor = os.open(folder, os.O_RDONLY)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
        if self._file:
            _close(self._file)
        self._file = file
        self._known = hashlib.sha256(data).digest()

    def close(self):
        if self._file:
            _close(self._file)
            self._file = None
