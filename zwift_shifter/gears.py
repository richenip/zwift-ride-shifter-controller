"""Virtual gear ratio tables and gear state management for Zwift Cog shifting."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence, Tuple

# Official Zwift default 24-speed sequential virtual shifting gear ratios
# (Gear 1 = easiest climbing gear 0.75, Gear 24 = hardest sprint gear 5.49).
DEFAULT_ZWIFT_24_GEAR_RATIOS: Tuple[float, ...] = (
    0.75,  # Gear 1
    0.87,  # Gear 2
    0.99,  # Gear 3
    1.11,  # Gear 4
    1.23,  # Gear 5
    1.38,  # Gear 6
    1.53,  # Gear 7
    1.68,  # Gear 8
    1.86,  # Gear 9
    2.04,  # Gear 10
    2.22,  # Gear 11
    2.40,  # Gear 12
    2.61,  # Gear 13
    2.82,  # Gear 14
    3.03,  # Gear 15
    3.24,  # Gear 16
    3.49,  # Gear 17
    3.74,  # Gear 18
    3.99,  # Gear 19
    4.24,  # Gear 20
    4.54,  # Gear 21
    4.84,  # Gear 22
    5.14,  # Gear 23
    5.49,  # Gear 24
)


@dataclass(frozen=True)
class GearChange:
    """Result of a shift operation."""

    previous_gear: int
    current_gear: int
    gear_ratio: float
    max_gear: int
    changed: bool


class VirtualGearbox:
    """1-based virtual gearbox managing gear index clamping and ratio lookups."""

    def __init__(
        self,
        ratios: Sequence[float] = DEFAULT_ZWIFT_24_GEAR_RATIOS,
        initial_gear: int = 12,
    ) -> None:
        if not ratios:
            raise ValueError("Gear ratio table must not be empty")
        cleaned = tuple(float(r) for r in ratios)
        if any(r <= 0 for r in cleaned):
            raise ValueError("All gear ratios must be strictly positive")
        self._ratios: Tuple[float, ...] = cleaned
        self._initial_gear: int = self._clamp(initial_gear)
        self._current_gear: int = self._initial_gear

    @property
    def ratios(self) -> Tuple[float, ...]:
        return self._ratios

    @property
    def min_gear(self) -> int:
        return 1

    @property
    def max_gear(self) -> int:
        return len(self._ratios)

    @property
    def current_gear(self) -> int:
        return self._current_gear

    @property
    def current_ratio(self) -> float:
        return self._ratios[self._current_gear - 1]

    def _clamp(self, gear: int) -> int:
        return max(1, min(len(self._ratios), int(gear)))

    def shift(self, delta: int) -> GearChange:
        """Shift by delta gears (+N = harder/higher gear, -N = easier/lower gear)."""
        prev = self._current_gear
        target = self._clamp(prev + int(delta))
        self._current_gear = target
        return GearChange(
            previous_gear=prev,
            current_gear=target,
            gear_ratio=self.current_ratio,
            max_gear=self.max_gear,
            changed=(target != prev),
        )

    def set_gear(self, gear: int) -> GearChange:
        """Jump directly to a 1-based gear index (clamped to valid bounds)."""
        prev = self._current_gear
        target = self._clamp(gear)
        self._current_gear = target
        return GearChange(
            previous_gear=prev,
            current_gear=target,
            gear_ratio=self.current_ratio,
            max_gear=self.max_gear,
            changed=(target != prev),
        )

    def reset(self) -> GearChange:
        """Reset back to initial_gear."""
        return self.set_gear(self._initial_gear)

    def ftms_resistance_level_tenths(
        self, min_level: int = 10, max_level: int = 200
    ) -> int:
        """Map current gear linearly onto an FTMS resistance level (0.1 increments).

        Used only when falling back to standard FTMS (0x1826) on trainers without
        native Zwift Virtual Shifting support.
        """
        if self.max_gear == 1:
            return min_level
        frac = (self._current_gear - 1) / float(self.max_gear - 1)
        return int(round(min_level + frac * (max_level - min_level)))
