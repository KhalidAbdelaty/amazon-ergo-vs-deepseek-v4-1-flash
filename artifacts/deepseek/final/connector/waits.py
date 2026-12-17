"""The single sleep path for all connector waits."""

import math
import os
import time

from .errors import ConfigError

SCALE_ENV = "CONNECTOR_SLEEP_SCALE"


class Waiter:
    """Performs every wait through one scaled sleep and records the unscaled total."""

    def __init__(self, scale=None):
        if scale is None:
            raw = os.environ.get(SCALE_ENV)
            if raw is None or raw.strip() == "":
                scale = 1.0
            else:
                try:
                    scale = float(raw)
                except (TypeError, ValueError) as exc:
                    raise ConfigError(f"{SCALE_ENV} must be a number: {raw!r}") from exc
        if (
            isinstance(scale, bool)
            or not isinstance(scale, (int, float))
            or not math.isfinite(float(scale))
            or float(scale) < 0
        ):
            raise ConfigError(f"{SCALE_ENV} must be a non-negative finite number")
        self._scale = float(scale)
        self.waited_seconds = 0.0

    def sleep(self, seconds):
        """Wait for ``seconds`` (scaled) and record the unscaled duration."""
        if seconds is None:
            return
        try:
            duration = float(seconds)
        except (TypeError, ValueError):
            duration = 0.0
        if not math.isfinite(duration) or duration < 0:
            duration = 0.0
        self.waited_seconds += duration
        scaled = duration * self._scale
        if scaled > 0:
            time.sleep(scaled)
