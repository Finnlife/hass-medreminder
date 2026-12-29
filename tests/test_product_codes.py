"""Tests for the codes printed on medication boxes."""

import unittest

from test_manager import _import_component_module

parse = _import_component_module("product_codes").parse_product_code

GS = "\x1d"
RS = "\x1e"
EOT = "\x04"
PZN = "01234562"
NTIN = f"04150{PZN}9"
GS1 = f"01{NTIN}17270531" + f"10A12{GS}21SERIAL1"
IFA = f"[)>{RS}06{GS}9N11{PZN}42{GS}1TA12{GS}D270531{GS}SSERIAL1{RS}{EOT}"


class ProductCodeTests(unittest.TestCase):
    def test_every_form_of_one_number_shares_a_key(self) -> None:
        stored = parse(PZN).keys
        for value in (
            f"PZN-{PZN}",
            f"PZN {PZN}",
            f"-{PZN}",
            PZN.lstrip("0"),
            NTIN,
            NTIN[1:],
            GS1,
            IFA,
        ):
            with self.subTest(value=value):
                self.assertTrue(stored & parse(value).keys)

    def test_different_numbers_share_none(self) -> None:
        self.assertFalse(parse("04150123456289").keys & parse("4012345678901").keys)
        self.assertFalse(parse(PZN).keys & parse("01234563").keys)

    def test_an_empty_code_matches_nothing(self) -> None:
        for value in ("", "  ", None, "PZN", "-"):
            with self.subTest(value=value):
                self.assertEqual(parse(value).keys, set())

    def test_gs1_and_ifa_carry_the_details_of_the_box(self) -> None:
        for value, expected in ((GS1, "gs1"), (f"]d2{GS1}", "gs1"), (IFA, "ifa")):
            with self.subTest(value=value):
                code = parse(value)
                self.assertEqual(code.format, expected)
                self.assertEqual(code.pzn, PZN)
                self.assertEqual(code.lot_number, "A12")
                self.assertEqual(code.expires_on, "2027-05-31")
                self.assertEqual(code.serial, "SERIAL1")

    def test_day_zero_is_the_end_of_the_month(self) -> None:
        self.assertEqual(parse(f"01{NTIN}17280200").expires_on, "2028-02-29")
        self.assertEqual(parse(f"01{NTIN}17271200").expires_on, "2027-12-31")

    def test_broken_fields_are_ignored(self) -> None:
        self.assertIsNone(parse(f"01{NTIN}17271300").expires_on)
        self.assertIsNone(parse(f"01{NTIN}17270231").expires_on)
        self.assertEqual(parse(f"01{NTIN}1727").pzn, PZN)
        self.assertEqual(parse(f"01{NTIN}99junk").pzn, PZN)


if __name__ == "__main__":
    unittest.main()
