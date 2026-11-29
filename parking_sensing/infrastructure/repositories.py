"""Repositories of the Parking Sensing bounded context."""
from datetime import datetime

from peewee import fn

from parking_sensing.domain.entities import SensorFeed, SensorReading
from parking_sensing.domain.value_objects import OutboxStatus, PassDirection, ReadingKind, SensorState
from parking_sensing.infrastructure.models import OutboxReadingModel, SensorFeedModel


class SensorFeedRepository:

    def find_or_open(self, sensor_id: str) -> SensorFeed:
        model = SensorFeedModel.get_or_none(SensorFeedModel.sensor_id == sensor_id)
        if model is None:
            return SensorFeed(sensor_id=sensor_id)
        return SensorFeed(
            sensor_id=model.sensor_id,
            last_reading_at=model.last_reading_at,
            forwarded_state=SensorState(model.forwarded_state) if model.forwarded_state else None,
            state_since=model.state_since,
            last_forwarded_at=model.last_forwarded_at,
            confirmed=model.confirmed,
        )

    def save(self, feed: SensorFeed) -> None:
        SensorFeedModel.insert(
            sensor_id=feed.sensor_id,
            last_reading_at=feed.last_reading_at,
            forwarded_state=feed.forwarded_state.value if feed.forwarded_state else None,
            state_since=feed.state_since,
            last_forwarded_at=feed.last_forwarded_at,
            confirmed=feed.confirmed,
        ).on_conflict_replace().execute()


class OutboxRepository:

    @staticmethod
    def _to_entity(model: OutboxReadingModel) -> SensorReading:
        return SensorReading(
            id=model.id,
            event_id=model.event_id,
            sensor_id=model.sensor_id,
            kind=ReadingKind(model.kind),
            state=SensorState(model.state) if model.state else None,
            direction=PassDirection(model.direction) if model.direction else None,
            reading_at=model.reading_at,
            battery=model.battery,
            rssi=model.rssi,
            status=OutboxStatus(model.status),
            attempts=model.attempts,
            last_error=model.last_error,
        )

    def add(self, reading: SensorReading) -> SensorReading:
        reading.id = OutboxReadingModel.insert(
            event_id=reading.event_id,
            sensor_id=reading.sensor_id,
            kind=reading.kind.value,
            state=reading.state.value if reading.state else None,
            direction=reading.direction.value if reading.direction else None,
            reading_at=reading.reading_at,
            battery=reading.battery,
            rssi=reading.rssi,
            status=reading.status.value,
            attempts=reading.attempts,
        ).execute()
        return reading

    def next_pending(self, limit: int) -> list[SensorReading]:
        """The oldest pending readings, in acceptance order."""
        query = (OutboxReadingModel.select()
                 .where(OutboxReadingModel.status == OutboxStatus.PENDING.value)
                 .order_by(OutboxReadingModel.id)
                 .limit(limit))
        return [self._to_entity(m) for m in query]

    def mark_published(self, reading_id: int, published_at: datetime) -> None:
        (OutboxReadingModel.update(status=OutboxStatus.PUBLISHED.value, published_at=published_at,
                                   attempts=OutboxReadingModel.attempts + 1, last_error=None)
         .where(OutboxReadingModel.id == reading_id).execute())

    def mark_rejected(self, reading_id: int, error: str, rejected_at: datetime) -> None:
        (OutboxReadingModel.update(status=OutboxStatus.REJECTED.value, published_at=rejected_at,
                                   attempts=OutboxReadingModel.attempts + 1, last_error=error[:500])
         .where(OutboxReadingModel.id == reading_id).execute())

    def mark_attempt_failed(self, reading_id: int, error: str) -> None:
        (OutboxReadingModel.update(attempts=OutboxReadingModel.attempts + 1, last_error=error[:500])
         .where(OutboxReadingModel.id == reading_id).execute())

    def purge_settled_before(self, moment: datetime) -> int:
        return (OutboxReadingModel.delete()
                .where((OutboxReadingModel.status != OutboxStatus.PENDING.value)
                       & (OutboxReadingModel.published_at < moment))
                .execute())

    def counts(self) -> dict[str, int]:
        rows = (OutboxReadingModel.select(OutboxReadingModel.status, fn.COUNT(OutboxReadingModel.id).alias("n"))
                .group_by(OutboxReadingModel.status))
        result = {status.value: 0 for status in OutboxStatus}
        for row in rows:
            result[row.status] = row.n
        return result

    def oldest_pending(self) -> SensorReading | None:
        pending = self.next_pending(1)
        return pending[0] if pending else None
