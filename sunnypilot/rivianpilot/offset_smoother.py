"""Rate-limited positioning requests; these are not physical displacement commands."""
import math


class OffsetSmoother:
  def __init__(self):
    self.position = 0.0
    self.velocity = 0.0

  def reset(self, position: float) -> None:
    self.position = position
    self.velocity = 0.0

  def update(self, target: float, dt: float, max_rate: float, ramp_time: float) -> float:
    if not all(math.isfinite(v) for v in (target, dt, max_rate, ramp_time)):
      raise ValueError("non-finite offset smoothing input")
    if dt <= 0 or max_rate <= 0 or ramp_time <= 0:
      raise ValueError("invalid offset smoothing limits")
    dt = min(dt, 0.5)
    # Approach the target progressively. Ramp time controls both the acceleration
    # ceiling and the final approach; it is not a promised completion duration.
    error = target - self.position
    desired_velocity = max(-max_rate, min(max_rate, error / ramp_time))
    max_delta = max_rate / ramp_time * dt
    self.velocity += max(-max_delta, min(max_delta, desired_velocity - self.velocity))
    # A newly lowered speed-based limit takes precedence over the ramp time.
    self.velocity = max(-max_rate, min(max_rate, self.velocity))
    step = self.velocity * dt
    if error == 0 or (step * error > 0 and abs(step) >= abs(error)):
      self.position, self.velocity = target, 0.0
    else:
      self.position += step
    return self.position
