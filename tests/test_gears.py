"""Unit tests for Zwift virtual gear tables and gearbox clamping."""

from __future__ import annotations

import unittest

from zwift_shifter.gears import DEFAULT_ZWIFT_24_GEAR_RATIOS, VirtualGearbox


class TestVirtualGearbox(unittest.TestCase):
    def test_default_24_speed_table(self) -> None:
        self.assertEqual(len(DEFAULT_ZWIFT_24_GEAR_RATIOS), 24)
        self.assertAlmostEqual(DEFAULT_ZWIFT_24_GEAR_RATIOS[0], 0.75)
        self.assertAlmostEqual(DEFAULT_ZWIFT_24_GEAR_RATIOS[11], 2.40)
        self.assertAlmostEqual(DEFAULT_ZWIFT_24_GEAR_RATIOS[-1], 5.49)
        # Strictly monotonically increasing
        for a, b in zip(DEFAULT_ZWIFT_24_GEAR_RATIOS, DEFAULT_ZWIFT_24_GEAR_RATIOS[1:]):
            self.assertLess(a, b)

    def test_shift_up_down_and_clamping(self) -> None:
        gb = VirtualGearbox(initial_gear=12)
        self.assertEqual(gb.current_gear, 12)
        self.assertAlmostEqual(gb.current_ratio, 2.40)

        c1 = gb.shift(1)
        self.assertTrue(c1.changed)
        self.assertEqual(c1.previous_gear, 12)
        self.assertEqual(c1.current_gear, 13)
        self.assertAlmostEqual(c1.gear_ratio, 2.61)

        # Clamp at top
        c_top = gb.shift(100)
        self.assertTrue(c_top.changed)
        self.assertEqual(c_top.current_gear, 24)
        self.assertAlmostEqual(c_top.gear_ratio, 5.49)

        c_noop = gb.shift(1)
        self.assertFalse(c_noop.changed)
        self.assertEqual(c_noop.current_gear, 24)

        # Clamp at bottom
        c_bot = gb.shift(-99)
        self.assertTrue(c_bot.changed)
        self.assertEqual(c_bot.current_gear, 1)
        self.assertAlmostEqual(c_bot.gear_ratio, 0.75)

        # Reset returns to initial gear
        c_reset = gb.reset()
        self.assertEqual(c_reset.current_gear, 12)

    def test_ftms_resistance_mapping(self) -> None:
        gb = VirtualGearbox(initial_gear=1)
        self.assertEqual(gb.ftms_resistance_level_tenths(10, 200), 10)
        gb.set_gear(24)
        self.assertEqual(gb.ftms_resistance_level_tenths(10, 200), 200)


if __name__ == "__main__":
    unittest.main()
