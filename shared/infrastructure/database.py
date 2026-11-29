"""Shared SQLite database of the edge gateway.

One :class:`peewee.SqliteDatabase` is shared by the ORM models of every bounded
context. It is created deferred so the path comes from the configuration (and
tests can point it to an in-memory database). WAL mode lets the HTTP threads
write while the publisher thread reads the outbox.
"""
from datetime import datetime, timezone

from peewee import CharField, SqliteDatabase

db = SqliteDatabase(None)


class UtcDateTimeField(CharField):
    """Timezone-aware UTC datetime stored as ISO-8601 text (SQLite has no time zone type).

    The fixed-width format keeps text order equal to time order, so range
    queries on this column stay correct.
    """

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("max_length", 32)
        super().__init__(*args, **kwargs)

    def db_value(self, value):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("UtcDateTimeField only stores timezone-aware datetimes.")
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")

    def python_value(self, value):
        return None if value is None else datetime.fromisoformat(value)


def init_db(path: str) -> None:
    """Bind the database to ``path`` and create the missing tables (idempotent)."""
    from iam.infrastructure.models import EdgeDeviceModel
    from parking_sensing.infrastructure.models import OutboxReadingModel, SensorFeedModel

    db.init(path, pragmas={"journal_mode": "wal", "foreign_keys": 1, "busy_timeout": 10000},
            check_same_thread=False, timeout=10)
    # The connection stays open: other threads open their own on first use (autoconnect),
    # and an in-memory database (tests) only lives as long as its connection.
    db.connect(reuse_if_open=True)
    db.create_tables([EdgeDeviceModel, SensorFeedModel, OutboxReadingModel], safe=True)
