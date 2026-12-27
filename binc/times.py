"""Moments, times on the clock, days and lengths, as one number each"""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from .encoding import string, varint
from .errors import InvalidOperation

_EPOCH = datetime(1970, 1, 1)
_FIRST_DAY = date(1970, 1, 1).toordinal()
_MS = timedelta(milliseconds=1)
_DAY = 86_400_000


class Time:
    """A time. `kind` and `value` are the numbers in the file, and `to_python` makes the type of Python from them.

    A kind that isn't one of these is from a later version, and is kept."""

    __slots__ = ("kind", "value", "zone")
    MOMENT, CLOCK, DAY, DAY_IN_EVERY_YEAR, LENGTH, LENGTH_IN_DAYS = range(1, 7)
    number = 85

    def __init__(self, kind, value, zone=""):
        limits = _LIMITS.get(kind)
        if limits and not limits[0] <= value <= limits[1]:
            raise InvalidOperation("the time is out of range")
        if zone and kind in _WITHOUT_ZONE:
            raise InvalidOperation("only a time on the clock has a time zone")
        self.kind = kind
        self.value = value
        self.zone = zone

    @classmethod
    def moment(cls, value):
        """A moment, from a `datetime` with a time zone. The zone is not stored."""
        if value.tzinfo is None:
            raise ValueError("a moment needs a time zone. Without one, it is a time on the clock.")
        return cls(cls.MOMENT, (value.astimezone(UTC).replace(tzinfo=None) - _EPOCH) // _MS)

    @classmethod
    def clock(cls, value, zone=""):
        """What a clock shows, from a `datetime`, with the name of a time zone, such as `Europe/Berlin`, or on every clock"""
        return cls(cls.CLOCK, (value.replace(tzinfo=None) - _EPOCH) // _MS, zone)

    @classmethod
    def day(cls, value):
        """A `date`"""
        return cls(cls.DAY, value.toordinal() - _FIRST_DAY)

    @classmethod
    def every_year(cls, month, day):
        """A day in every year, such as a birthday"""
        return cls(cls.DAY_IN_EVERY_YEAR, date(2000, month, day).toordinal() - _FIRST_DAY)

    @classmethod
    def length(cls, value):
        """A `timedelta`"""
        return cls(cls.LENGTH, value // _MS)

    @classmethod
    def days(cls, count):
        """A length in days, which ends at the same time on the clock"""
        return cls(cls.LENGTH_IN_DAYS, count)

    @classmethod
    def of(cls, value):
        """What fits to a type of Python: a `datetime` with a time zone is a moment, and one without is a time on the clock"""
        if isinstance(value, datetime):
            return cls.clock(value) if value.tzinfo is None else cls.moment(value)
        return cls.day(value) if isinstance(value, date) else cls.length(value)

    @classmethod
    def read(cls, r):
        return cls(r.varint(), int.from_bytes(r.bytes(8), "big", signed=True), r.string())

    def encode(self):
        try:
            value = self.value.to_bytes(8, "big", signed=True)
        except OverflowError:
            raise InvalidOperation("the time is out of range") from None
        return varint(self.kind) + value + string(self.zone)

    def to_python(self):
        """A `datetime`, a `date`, or a `timedelta`. A day in every year is in the year 2000. A time on the clock has the time
        zone, if Python knows it. Fails with `ValueError` for what Python has no type for."""
        try:
            if self.kind == self.MOMENT:
                return (_EPOCH + timedelta(milliseconds=self.value)).replace(tzinfo=UTC)
            if self.kind == self.CLOCK:
                value = _EPOCH + timedelta(milliseconds=self.value)
                return value.replace(tzinfo=ZoneInfo(self.zone)) if self.zone else value
            if self.kind in (self.DAY, self.DAY_IN_EVERY_YEAR):
                return date.fromordinal(self.value + _FIRST_DAY)
            if self.kind == self.LENGTH:
                return timedelta(milliseconds=self.value)
            if self.kind == self.LENGTH_IN_DAYS:
                return timedelta(days=self.value)
        except (OverflowError, KeyError, OSError) as e:
            raise ValueError(f"Python can't show {self}: {e}") from e
        raise ValueError(f"unknown kind of time: {self.kind}")

    def _key(self):
        return self.kind, self.value, self.zone

    def __eq__(self, other):
        return self._key() == other._key() if isinstance(other, Time) else NotImplemented

    def __hash__(self):
        return hash(self._key())

    def __repr__(self):
        zone = f", {self.zone!r}" if self.zone else ""
        return f"Time({self.kind}, {self.value}{zone})"

    def __str__(self):
        """The text from ISO 8601, or RFC 9557 with a time zone, as all tools of binc show it"""
        zone = f"[{self.zone}]" if self.zone else ""
        if self.kind in (self.MOMENT, self.CLOCK):
            time = _EPOCH + timedelta(milliseconds=self.value)
            text = time.isoformat(timespec="milliseconds" if time.microsecond else "seconds")
            if time.microsecond:
                text = text.rstrip("0")
            return text + (zone or ("Z" if self.kind == self.MOMENT else ""))
        if self.kind == self.DAY:
            return self.to_python().isoformat()
        if self.kind == self.DAY_IN_EVERY_YEAR:
            return self.to_python().strftime("--%m-%d")
        sign, size = "-" if self.value < 0 else "", abs(self.value)
        if self.kind == self.LENGTH_IN_DAYS:
            return f"{sign}P{size}D"
        if self.kind == self.LENGTH:
            hours, minutes, ms = size // 3_600_000, size // 60_000 % 60, size % 60_000
            seconds = f"{ms // 1000}.{ms % 1000:03}".rstrip("0").rstrip(".")
            parts = f"{hours}H" * (hours > 0) + f"{minutes}M" * (minutes > 0) + f"{seconds}S" * (ms > 0)
            return f"{sign}PT{parts or '0S'}"
        return f"kind {self.kind}: {self.value}{zone}"


_FIRST = date(1, 1, 1).toordinal() - _FIRST_DAY
_LAST = date(9999, 12, 31).toordinal() - _FIRST_DAY
_LIMITS = {
    Time.MOMENT: (_FIRST * _DAY, (_LAST + 1) * _DAY - 1),
    Time.CLOCK: (_FIRST * _DAY, (_LAST + 1) * _DAY - 1),
    Time.DAY: (_FIRST, _LAST),
    Time.DAY_IN_EVERY_YEAR: tuple(date(2000, m, d).toordinal() - _FIRST_DAY for m, d in ((1, 1), (12, 31))),
}
_WITHOUT_ZONE = (Time.MOMENT, Time.DAY, Time.DAY_IN_EVERY_YEAR, Time.LENGTH, Time.LENGTH_IN_DAYS)


def timestamp(value):
    """Milliseconds since 1970 for the time of a transaction or a comment. `None` is unknown, and `datetime`s without a time zone
    are in the one of the computer."""
    if value is None:
        return 0
    if isinstance(value, datetime):
        return Time.moment(value if value.tzinfo else value.astimezone()).value
    return int(value)


def now():
    return timestamp(datetime.now(UTC))
