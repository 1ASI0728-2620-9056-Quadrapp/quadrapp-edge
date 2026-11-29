"""Domain services of the Parking Sensing bounded context of the edge."""
from parking_sensing.domain.errors import InvalidReadingError
from parking_sensing.domain.value_objects import SensorState

#: HC-SR04 range; anything outside it is a failed echo, not a measurement.
MIN_DISTANCE_CM = 2.0
MAX_DISTANCE_CM = 400.0


class SpaceDetectionPolicy:
    """Turns the distance measured by an ultrasonic space sensor into a space state.

    The sensor points at the space: a car standing there shortens the echo.
    A hysteresis band keeps a car parked right at the threshold from flipping
    the state on every sample: once OCCUPIED, the distance has to exceed the
    threshold plus the band before the space reads FREE again.
    """

    def __init__(self, occupied_distance_cm: float, hysteresis_cm: float):
        if occupied_distance_cm <= MIN_DISTANCE_CM or hysteresis_cm < 0:
            raise ValueError("Invalid space detection thresholds.")
        self.occupied_distance_cm = occupied_distance_cm
        self.hysteresis_cm = hysteresis_cm

    def classify(self, distance_cm: float, previous_state: SensorState | None) -> SensorState:
        if isinstance(distance_cm, bool) or not isinstance(distance_cm, (int, float)):
            raise InvalidReadingError("distanceCm must be a number.")
        if not MIN_DISTANCE_CM <= distance_cm <= MAX_DISTANCE_CM:
            raise InvalidReadingError(
                f"distanceCm must be between {MIN_DISTANCE_CM:g} and {MAX_DISTANCE_CM:g} (sensor range).")
        threshold = self.occupied_distance_cm
        if previous_state is SensorState.OCCUPIED:
            threshold += self.hysteresis_cm
        return SensorState.OCCUPIED if distance_cm <= threshold else SensorState.FREE
