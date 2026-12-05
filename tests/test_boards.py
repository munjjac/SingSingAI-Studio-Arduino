import unittest

from hardware_studio.boards import assignment_to_context, get_board, validate_assignments


def row(pin, function="digital_out", **values):
    return {"id": f"row-{pin}-{function}", "name": "", "pin": pin, "function": function, **values}


class BoardTests(unittest.TestCase):
    def codes(self, result):
        return {error["code"] for error in result["errors"]}

    def test_free_pins_and_s3_gpio46_is_output_capable(self):
        result = validate_assignments([row(4), row(46)])
        self.assertTrue(result["valid"])
        self.assertTrue(result["warnings"])
        pin = next(pin for pin in get_board()["pins"] if pin["number"] == 46)
        self.assertIn("digital_out", pin["capabilities"])

    def test_reserved_pins_and_unexposed_pin_are_rejected(self):
        result = validate_assignments([row(19), row(20), row(48), row(26)])
        self.assertFalse(result["valid"])
        self.assertIn("reserved_pin", self.codes(result))
        self.assertIn("unknown_pin", self.codes(result))

    def test_adc_and_duplicate_pin(self):
        result = validate_assignments([row(35, "adc"), row(4), row(4, "digital_in")])
        self.assertEqual({"unsupported_function", "duplicate_pin"}, self.codes(result))

    def test_pwm_groups_share_timers_but_channels_are_limited(self):
        pins = [1, 2, 4, 5, 6, 7, 8, 9]
        result = validate_assignments([row(pin, "pwm", frequency=1000, resolution=10) for pin in pins])
        self.assertTrue(result["valid"])
        self.assertEqual(1, result["resources"]["pwm_timers_used"])
        result = validate_assignments([row(pin, "pwm", frequency=1000) for pin in pins + [10]])
        self.assertIn("pwm_channels_exhausted", self.codes(result))

    def test_pwm_timer_and_clock_limits(self):
        result = validate_assignments([row(pin, "pwm", frequency=1000 + pin) for pin in range(4, 9)])
        self.assertIn("pwm_timers_exhausted", self.codes(result))
        self.assertIn("pwm_clock_limit", self.codes(validate_assignments([row(4, "pwm", frequency=1_000_000, resolution=14)])))
        self.assertIn("invalid_pwm_frequency", self.codes(validate_assignments([row(4, "pwm", frequency=float("nan"))])))

    def test_i2c_bus_sharing_and_address_conflict(self):
        rows = [row(8, "i2c_sda", id="a-sda", name="sensor A", bus="Wire", address="0x40"),
                row(9, "i2c_scl", id="a-scl", name="sensor A", bus="Wire", address="0x40"),
                row(8, "i2c_sda", id="b-sda", name="sensor B", bus="Wire", address="0x41"),
                row(9, "i2c_scl", id="b-scl", name="sensor B", bus="Wire", address="0x41")]
        self.assertTrue(validate_assignments(rows)["valid"])
        rows[2]["address"] = "0x40"
        self.assertIn("i2c_address_conflict", self.codes(validate_assignments(rows)))

    def test_i2c_missing_pair_pin_mismatch_and_controller_limit(self):
        result = validate_assignments([row(8, "i2c_sda")])
        self.assertIn("i2c_pair_missing", self.codes(result))
        result = validate_assignments([row(8, "i2c_sda"), row(9, "i2c_scl"), row(10, "i2c_sda")])
        self.assertIn("bus_pin_mismatch", self.codes(result))
        rows = [row(pin, func, bus=str(bus)) for bus, pins in enumerate([(1, 2), (4, 5), (6, 7)])
                for pin, func in zip(pins, ("i2c_sda", "i2c_scl"))]
        self.assertIn("i2c_buses_exhausted", self.codes(validate_assignments(rows)))

    def test_malformed_values_return_errors_not_exceptions(self):
        for value in ({}, "invalid", None, [None], [row(True)], [row(4, function=[])], [row(4, bus=[])], [row(4, id=[])]):
            with self.subTest(value=value):
                self.assertFalse(validate_assignments(value)["valid"])

    def test_profile_is_fresh_and_context_preserves_assignments(self):
        board = get_board()
        board["pins"].clear()
        self.assertGreater(len(get_board()["pins"]), 30)
        context = assignment_to_context([row(5, name="LED")])
        self.assertIn('"pin": 5', context)
        self.assertIn("LED", context)


if __name__ == "__main__":
    unittest.main()
