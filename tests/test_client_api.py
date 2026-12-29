"""Tests for what the HTTP API is built on: scans, views and safe repetition."""

from datetime import datetime, timedelta
import unittest

from test_manager import FakeHass, _import_component_module, manager_module

client_data = _import_component_module("client_data")
backup = _import_component_module("backup")
errors = _import_component_module("errors")

EAN = "4012345678901"
OTHER_EAN = "4098765432109"
NTIN = "04150012345629"


def _at(minutes: float) -> str:
    return (datetime.now().astimezone() + timedelta(minutes=minutes)).isoformat()


def _medication(item_id: str, name: str, barcode: str, code: str) -> dict:
    return {
        "id": item_id,
        "name": name,
        "unit": "pieces",
        "strength": "10 mg",
        "stock": 0,
        "stock_mode": "packages",
        "low_stock_threshold": 2.0,
        "barcode": barcode,
        "scan_code": code,
    }


def _package(item_id: str, medication_id: str, lot: str, quantity: float) -> dict:
    return {
        "id": item_id,
        "medication_id": medication_id,
        "nickname": item_id.title(),
        "lot_number": lot,
        "expires_on": None,
        "external_code": "",
        "initial_quantity": 20.0,
        "remaining_quantity": quantity,
        "created_at": "2026-01-01T00:00:00+02:00",
        "scan_code": f"medPKG{item_id[-1].upper()}2",
    }


def _intake(item_id: str, minutes: float, doses: dict[str, float], code: str) -> dict:
    return {
        "id": item_id,
        "regimen_id": None,
        "regimen_name": item_id.title(),
        "unplanned": False,
        "ad_hoc": True,
        "scheduled_at": _at(minutes),
        "status": "pending",
        "items": [
            {
                "medication_id": medication_id,
                "planned_dose": dose,
                "taken_dose": 0,
                "allocations": [],
            }
            for medication_id, dose in doses.items()
        ],
        "taken_at": None,
        "snoozed_until": None,
        "completed_by": None,
        "scan_code": code,
    }


class ClientApiTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.hass = FakeHass()
        self.manager = manager_module.MedicationManager(self.hass)
        self.manager.data = {
            "medications": [
                _medication("a", "Alpha", EAN, "medAAAAA"),
                _medication("b", "Beta", NTIN, "medBBBBB"),
            ],
            "packages": [
                _package("box_a", "a", "L1", 10.0),
                _package("box_b", "a", "L2", 10.0),
                _package("box_c", "b", "", 5.0),
            ],
            "regimens": [],
            "occurrences": [
                _intake("yesterday", -1440, {"a": 1}, "medYYYYY"),
                _intake("now", -10, {"a": 2, "b": 1}, "medNNNNN"),
                _intake("tonight", 600, {"a": 1}, "medTTTTT"),
            ],
            "last_generated_at": None,
        }
        self.manager._recalculate_all_package_stock()

    def stock(self, medication_id: str) -> float:
        return self.manager.find("medications", medication_id)["stock"]

    async def assert_refused(self, code: str, awaitable) -> None:
        with self.assertRaises(errors.RequestError) as caught:
            await awaitable
        self.assertEqual(caught.exception.code, code)


class ScanTests(ClientApiTestCase):
    def scan(self, code: str) -> dict:
        return client_data.scan(self.manager, code)

    def assert_scan_refused(self, code: str, value: str) -> None:
        with self.assertRaises(errors.RequestError) as caught:
            self.scan(value)
        self.assertEqual(caught.exception.code, code)

    def test_an_ean_offers_the_intake_that_is_due_now(self) -> None:
        result = self.scan(EAN)
        self.assertEqual(result["kind"], "medication")
        self.assertEqual(result["medication"]["id"], "a")
        self.assertEqual(result["suggested_intake_id"], "now")
        self.assertEqual(
            [item["id"] for item in result["open_intakes"]],
            ["yesterday", "now", "tonight"],
        )

    def test_a_scan_records_nothing(self) -> None:
        before = backup.deepcopy(self.manager.data)
        for code in (EAN, "medAAAAA", "medPKGA2", "medNNNNN"):
            self.scan(code)
        self.assertEqual(self.manager.data, before)
        self.assertEqual(self.hass.bus.events, [])

    def test_a_far_intake_is_listed_but_not_suggested(self) -> None:
        self.manager.data["occurrences"] = [
            _intake("tonight", 600, {"a": 1}, "medTTTTT")
        ]
        result = self.scan(EAN)
        self.assertIsNone(result["suggested_intake_id"])
        self.assertEqual(len(result["open_intakes"]), 1)

    def test_an_intake_due_shortly_is_suggested(self) -> None:
        self.manager.data["occurrences"] = [_intake("soon", 45, {"a": 1}, "medSSSSS")]
        self.assertEqual(self.scan(EAN)["suggested_intake_id"], "soon")

    def test_an_already_taken_part_is_not_offered_again(self) -> None:
        self.manager.data["occurrences"][1]["items"][1]["taken_dose"] = 1
        self.manager.data["occurrences"][1]["status"] = "partial"
        self.assertEqual(self.scan("medBBBBB")["open_intakes"], [])

    async def test_a_scan_names_what_was_taken_lately(self) -> None:
        self.assertEqual(self.scan(EAN)["recent_intakes"], [])
        old = await self.manager.async_record_unplanned_intake(
            [{"medication_id": "a", "dose": 1}],
            taken_at=datetime.now().astimezone() - timedelta(hours=25),
        )
        extra = await self.manager.async_record_unplanned_intake(
            [{"medication_id": "a", "dose": 2}],
            taken_at=datetime.now().astimezone() - timedelta(hours=2),
        )
        await self.manager.async_record_intake("now", {"a": 1})
        await self.manager.async_skip("yesterday")
        recent = self.scan(EAN)["recent_intakes"]
        self.assertEqual(
            [(entry["intake_id"], entry["taken_dose"]) for entry in recent],
            [("now", 1), (extra["id"], 2)],
        )
        self.assertNotIn(old["id"], [entry["intake_id"] for entry in recent])
        self.assertEqual(self.scan("medBBBBB")["recent_intakes"], [])

    def test_boxes_are_listed_in_the_order_they_are_used(self) -> None:
        self.manager.data["packages"][1]["expires_on"] = "2027-01-31"
        medication = self.scan(EAN)["medication"]
        self.assertEqual(
            [box["id"] for box in medication["packages"]], ["box_b", "box_a"]
        )
        plan = self.manager.package_plan("a", 1)
        self.assertEqual(plan[0]["package_id"], "box_b")

    def test_own_codes_resolve_in_any_case(self) -> None:
        self.assertEqual(self.scan(" medpkga2 ")["package"]["id"], "box_a")
        self.assertEqual(self.scan("MEDAAAAA")["medication"]["id"], "a")
        result = self.scan("medNNNNN")
        self.assertEqual(result["kind"], "intake")
        self.assertEqual(result["suggested_intake_id"], "now")

    def test_the_code_of_a_closed_intake_suggests_nothing(self) -> None:
        self.manager.data["occurrences"][1]["status"] = "taken"
        result = self.scan("medNNNNN")
        self.assertIsNone(result["suggested_intake_id"])
        self.assertEqual(result["open_intakes"][0]["status"], "taken")

    def test_the_lot_tells_boxes_of_one_product_apart(self) -> None:
        self.manager.data["medications"][0]["barcode"] = NTIN
        self.manager.data["medications"][1]["barcode"] = ""
        result = self.scan(f"01{NTIN}17270531" + "10L2")
        self.assertEqual(result["package"]["id"], "box_b")
        self.assertEqual(result["printed"]["expires_on"], "2027-05-31")
        self.assertIsNone(self.scan(f"01{NTIN}10OTHER")["package"])

    def test_a_code_shared_by_two_boxes_names_no_box(self) -> None:
        for package in self.manager.data["packages"][:2]:
            package["external_code"] = OTHER_EAN
        result = self.scan(OTHER_EAN)
        self.assertEqual(result["medication"]["id"], "a")
        self.assertIsNone(result["package"])
        self.manager.data["packages"][0]["remaining_quantity"] = 0
        self.assertEqual(self.scan(OTHER_EAN)["package"]["id"], "box_b")

    def test_a_code_of_two_medications_is_refused(self) -> None:
        self.manager.data["medications"][1]["barcode"] = EAN
        self.assert_scan_refused("ambiguous_code", EAN)

    def test_unknown_codes_are_refused(self) -> None:
        for value in ("medZZZZZ", OTHER_EAN, "https://example.org", "-"):
            with self.subTest(value=value):
                self.assert_scan_refused("unknown_code", value)


class RepeatedRequestTests(ClientApiTestCase):
    async def test_a_repeated_part_is_recorded_once(self) -> None:
        for _ in range(3):
            intake = await self.manager.async_record_intake(
                "now", {"a": 1}, "user", request_id="request-1"
            )
        self.assertEqual(intake["items"][0]["taken_dose"], 1)
        self.assertEqual(self.stock("a"), 19)
        await self.manager.async_record_intake(
            "now", {"a": 1}, "user", request_id="request-2"
        )
        self.assertEqual(self.stock("a"), 18)

    async def test_a_repeated_complete_intake_still_answers(self) -> None:
        await self.manager.async_record_intake("now", request_id="request-1")
        again = await self.manager.async_record_intake("now", request_id="request-1")
        self.assertEqual(again["status"], "taken")
        self.assertEqual(self.stock("a"), 18)

    async def test_an_intake_closed_by_someone_else_is_refused(self) -> None:
        await self.manager.async_record_intake("now")
        await self.assert_refused(
            "intake_closed",
            self.manager.async_record_intake("now", request_id="request-1"),
        )

    async def test_a_repeated_unplanned_intake_is_recorded_once(self) -> None:
        items = [{"medication_id": "a", "dose": 2}]
        first = await self.manager.async_record_unplanned_intake(
            items, "user", request_id="request-1"
        )
        again = await self.manager.async_record_unplanned_intake(
            items, "user", request_id="request-1"
        )
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(self.stock("a"), 18)

    async def test_a_request_id_belongs_to_one_intake(self) -> None:
        await self.manager.async_record_intake("now", request_id="request-1")
        await self.assert_refused(
            "request_id_conflict",
            self.manager.async_record_intake("yesterday", request_id="request-1"),
        )
        await self.assert_refused(
            "request_id_conflict",
            self.manager.async_record_unplanned_intake(
                [{"medication_id": "a", "dose": 1}], request_id="request-1"
            ),
        )
        self.assertEqual(self.stock("a"), 18)

    async def test_a_refused_request_may_be_repeated(self) -> None:
        self.manager.data["packages"][2]["remaining_quantity"] = 0
        self.manager._recalculate_all_package_stock()
        await self.assert_refused(
            "not_enough_stock",
            self.manager.async_record_intake("now", request_id="request-1"),
        )
        self.assertEqual(self.stock("a"), 20)
        self.manager.data["packages"][2]["remaining_quantity"] = 5
        self.manager._recalculate_all_package_stock()
        intake = await self.manager.async_record_intake("now", request_id="request-1")
        self.assertEqual(intake["status"], "taken")

    async def test_refusals_carry_their_code(self) -> None:
        record = self.manager.async_record_intake
        await self.assert_refused("unknown_intake", record("gone", request_id="r" * 8))
        await self.assert_refused(
            "unknown_medication", record("now", {"a": 1, "x": 1}, request_id="r" * 8)
        )
        await self.assert_refused(
            "invalid_dose", record("now", {"a": 3}, request_id="r" * 8)
        )
        await self.assert_refused(
            "unknown_medication",
            self.manager.async_record_unplanned_intake(
                [{"medication_id": "x", "dose": 1}]
            ),
        )

    async def test_without_a_request_id_nothing_changes(self) -> None:
        await self.manager.async_record_intake("now")
        again = await self.manager.async_record_intake("now")
        self.assertEqual(again["status"], "taken")
        self.assertNotIn("request_ids", again)

    def test_a_backup_keeps_only_valid_request_ids(self) -> None:
        self.assertEqual(backup._request_ids(["request-1"]), ["request-1"])
        for value in ("request-1", ["<img src=x>"], [1], [None], {}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                backup._request_ids(value)


class ViewTests(ClientApiTestCase):
    def test_the_overview_separates_open_and_closed(self) -> None:
        closed = _intake("done", -1, {"a": 1}, "medDDDDD")
        closed.update(status="taken", taken_at=_at(0))
        old = _intake("old", -4000, {"a": 1}, "medRRRRR")
        old.update(status="taken", taken_at=_at(-4000))
        self.manager.data["occurrences"] += [closed, old]
        result = client_data.list_intakes(self.manager)
        self.assertEqual(
            [item["id"] for item in result["open"]], ["yesterday", "now", "tonight"]
        )
        self.assertEqual([item["id"] for item in result["closed_today"]], ["done"])
        self.assertEqual(
            [item["due"] for item in result["open"]], [True, True, False]
        )

    def test_an_open_intake_says_which_box_to_take_from(self) -> None:
        intake = client_data.intake_view(
            self.manager, self.manager.data["occurrences"][1]
        )
        self.assertEqual(intake["items"][0]["remaining_dose"], 2)
        self.assertEqual(
            intake["items"][0]["take_from"],
            [{"package_id": "box_a", "nickname": "Box_A", "amount": 2.0}],
        )

    def test_an_intake_of_a_deleted_medication_is_still_shown(self) -> None:
        self.manager.data["medications"] = []
        intake = client_data.intake_view(
            self.manager, self.manager.data["occurrences"][1]
        )
        self.assertIsNone(intake["items"][0]["name"])

    def test_medications_list_only_boxes_that_hold_something(self) -> None:
        self.manager.data["packages"][0]["remaining_quantity"] = 0
        result = client_data.list_medications(self.manager)["medications"]
        self.assertEqual([item["name"] for item in result], ["Alpha", "Beta"])
        self.assertEqual([box["id"] for box in result[0]["packages"]], ["box_b"])


if __name__ == "__main__":
    unittest.main()
