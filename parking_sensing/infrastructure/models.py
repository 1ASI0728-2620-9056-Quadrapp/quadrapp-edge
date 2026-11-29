"""Peewee models of the Parking Sensing bounded context.

* ``sensor_feeds``: one row per sensor, the memory of :class:`SensorFeed`.
* ``outbox_readings``: the store-and-forward outbox. Readings are published in
  ``id`` order, which is the order they were accepted in.
"""
from peewee import AutoField, BooleanField, CharField, IntegerField, Model, TextField

from shared.infrastructure.database import UtcDateTimeField, db


class SensorFeedModel(Model):
    sensor_id = CharField(primary_key=True, max_length=80)
    last_reading_at = UtcDateTimeField(null=True)
    forwarded_state = CharField(max_length=10, null=True)
    state_since = UtcDateTimeField(null=True)
    last_forwarded_at = UtcDateTimeField(null=True)
    confirmed = BooleanField(default=False)

    class Meta:
        database = db
        table_name = "sensor_feeds"


class OutboxReadingModel(Model):
    id = AutoField()
    event_id = CharField(max_length=36, unique=True)
    sensor_id = CharField(max_length=80)
    kind = CharField(max_length=10)
    state = CharField(max_length=10, null=True)
    direction = CharField(max_length=3, null=True)
    reading_at = UtcDateTimeField()
    battery = IntegerField(null=True)
    rssi = IntegerField(null=True)
    status = CharField(max_length=10, index=True)
    attempts = IntegerField(default=0)
    last_error = TextField(null=True)
    published_at = UtcDateTimeField(null=True, index=True)

    class Meta:
        database = db
        table_name = "outbox_readings"
