"""Peewee model of the IAM bounded context (table ``edge_devices``)."""
from peewee import BooleanField, CharField, Model

from shared.infrastructure.database import UtcDateTimeField, db


class EdgeDeviceModel(Model):
    hardware_id = CharField(primary_key=True, max_length=80)
    device_type = CharField(max_length=20)
    api_key_hash = CharField(max_length=64)
    active = BooleanField(default=True)
    registered_at = UtcDateTimeField()

    class Meta:
        database = db
        table_name = "edge_devices"
