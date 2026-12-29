"""Focused invariant tests for stock mutation behavior."""

from datetime import datetime, timedelta, timezone
import importlib
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch


def _install_home_assistant_stubs() -> None:
    """Install the tiny subset needed to import the manager without Home Assistant."""
    ha = types.ModuleType("homeassistant")
    core = types.ModuleType("homeassistant.core")
    helpers = types.ModuleType("homeassistant.helpers")
    event = types.ModuleType("homeassistant.helpers.event")
    storage = types.ModuleType("homeassistant.helpers.storage")
    util = types.ModuleType("homeassistant.util")
    dt = types.ModuleType("homeassistant.util.dt")

    class Store:
        def __init__(self, *_args, **_kwargs):
            self.saved = []

        @classmethod
        def __class_getitem__(cls, _item):
            return cls

        async def async_load(self):
            return None

        async def async_save(self, data):
            self.saved.append(data)

    core.Event = object
    core.HomeAssistant = object
    core.callback = lambda function: function
    event.async_track_time_interval = lambda *_args, **_kwargs: lambda: None
    storage.Store = Store
    dt.now = lambda: datetime.now().astimezone()
    dt.parse_datetime = lambda value: datetime.fromisoformat(value) if value else None
    dt.as_local = lambda value: value.astimezone()
    util.dt = dt
    sys.modules.update(
        {
            "homeassistant": ha,
            "homeassistant.core": core,
            "homeassistant.helpers": helpers,
            "homeassistant.helpers.event": event,
            "homeassistant.helpers.storage": storage,
            "homeassistant.util": util,
            "homeassistant.util.dt": dt,
        }
    )


def _import_component_module(name: str):
    root = Path(__file__).parents[1] / "custom_components" / "medreminder"
    package = types.ModuleType("custom_components.medreminder")
    package.__path__ = [str(root)]
    custom_components = types.ModuleType("custom_components")
    custom_components.__path__ = [str(root.parent)]
    sys.modules.setdefault("custom_components", custom_components)
    sys.modules.setdefault("custom_components.medreminder", package)
    return importlib.import_module(f"custom_components.medreminder.{name}")


_install_home_assistant_stubs()
manager_module = _import_component_module("manager")
models_module = _import_component_module("models")
migrations_module = _import_component_module("migrations")
const_module = _import_component_module("const")


class FakeBus:
    def __init__(self):
        self.events = []

    def async_fire(self, event, data):
        self.events.append((event, data))


class FakeServices:
    def __init__(self):
        self.calls = []

    def has_service(self, _domain, _service):
        return True

    async def async_call(self, domain, service, data, blocking=False):
        self.calls.append((domain, service, data, blocking))

    def async_services(self):
        return {"notify": {"phone": object()}}


class FakeHass:
    def __init__(self, language="en"):
        self.bus = FakeBus()
        self.services = FakeServices()
        self.config = types.SimpleNamespace(language=language)
        self.states = types.SimpleNamespace(async_all=lambda _domain: [])


class ManagerInvariantTests(unittest.IsolatedAsyncioTestCase):
    def manager_with_occurrence(self, second_stock: float):
        manager = manager_module.MedicationManager(FakeHass())
        manager.data = {
            "medications": [
                {
                    "id": "a",
                    "name": "A",
                    "unit": "pieces",
                    "stock": 10.0,
                    "stock_mode": "packages",
                    "low_stock_threshold": 2.0,
                },
                {
                    "id": "b",
                    "name": "B",
                    "unit": "pieces",
                    "stock": second_stock,
                    "stock_mode": "packages",
                    "low_stock_threshold": 2.0,
                },
            ],
            "regimens": [],
            # Stock always originates from physical packages.
            "packages": [
                {
                    "id": "base_a",
                    "medication_id": "a",
                    "nickname": "Base A",
                    "lot_number": "",
                    "expires_on": None,
                    "external_code": "",
                    "initial_quantity": 10.0,
                    "remaining_quantity": 10.0,
                    "created_at": "2026-01-01T00:00:00+02:00",
                },
                {
                    "id": "base_b",
                    "medication_id": "b",
                    "nickname": "Base B",
                    "lot_number": "",
                    "expires_on": None,
                    "external_code": "",
                    "initial_quantity": max(second_stock, 0.001),
                    "remaining_quantity": second_stock,
                    "created_at": "2026-01-01T00:00:00+02:00",
                },
            ],
            "occurrences": [
                {
                    "id": "ticket",
                    "regimen_id": "plan",
                    "scheduled_at": "2026-08-31T13:00:00+02:00",
                    "status": "pending",
                    "taken_at": None,
                    "completed_by": None,
                    "snoozed_until": None,
                    "last_reminded_at": None,
                    "reminders_sent": 0,
                    "items": [
                        {"medication_id": "a", "planned_dose": 1.0, "taken_dose": 0.0},
                        {"medication_id": "b", "planned_dose": 1.0, "taken_dose": 0.0},
                    ],
                }
            ],
        }
        return manager

    async def test_package_booking_is_atomic_across_medications(self) -> None:
        manager = self.manager_with_occurrence(second_stock=0.5)
        for medication in manager.data["medications"]:
            medication["stock_mode"] = "packages"
        manager.data["packages"] = [
            {
                "id": "pa",
                "medication_id": "a",
                "nickname": "Apollo",
                "lot_number": "A1",
                "expires_on": "2027-01-01",
                "initial_quantity": 10.0,
                "remaining_quantity": 10.0,
                "created_at": "2026-01-01T00:00:00+00:00",
                "external_code": "",
            },
            {
                "id": "pb",
                "medication_id": "b",
                "nickname": "Bumblebee",
                "lot_number": "B1",
                "expires_on": "2027-01-01",
                "initial_quantity": 0.5,
                "remaining_quantity": 0.5,
                "created_at": "2026-01-01T00:00:00+00:00",
                "external_code": "",
            },
        ]
        with self.assertRaises(ValueError):
            await manager.async_record_intake("ticket", {"a": 1, "b": 1})
        self.assertEqual(
            [10.0, 0.5],
            [item["remaining_quantity"] for item in manager.data["packages"]],
        )
        self.assertEqual(
            [0.0, 0.0],
            [item["taken_dose"] for item in manager.data["occurrences"][0]["items"]],
        )

    async def test_new_package_adds_to_derived_stock(self) -> None:
        manager = self.manager_with_occurrence(second_stock=10)
        created = await manager.async_save_package(
            {
                "medication_id": "a",
                "quantity": 5,
                "nickname": "",
                "lot_number": "NEW",
                "expires_on": "2027-01-01",
            }
        )
        packages = [
            item for item in manager.data["packages"] if item["medication_id"] == "a"
        ]
        self.assertIn(created["nickname"], const_module.PACKAGE_NICKNAMES)
        self.assertRegex(created["scan_code"], r"^med[A-Z2-9]{5}$")
        self.assertEqual(
            {"Base A", created["nickname"]},
            {item["nickname"] for item in packages},
        )
        self.assertEqual(15.0, manager.data["medications"][0]["stock"])
        self.assertEqual("packages", manager.data["medications"][0]["stock_mode"])

    async def test_delete_all_data_requires_confirmation_and_clears_store(self) -> None:
        manager = self.manager_with_occurrence(second_stock=10)
        with self.assertRaises(ValueError):
            await manager.async_delete_all_data("delete")
        self.assertEqual(2, len(manager.data["medications"]))

        await manager.async_delete_all_data("DELETE")
        self.assertEqual(models_module.empty_data(), manager.data)
        self.assertEqual(models_module.empty_data(), manager._store.saved[-1])

    async def test_full_backup_can_restore_replaced_data(self) -> None:
        manager = manager_module.MedicationManager(FakeHass())
        medication = await manager.async_save_medication(
            {"name": "Backup medicine", "unit": "pieces", "low_stock_threshold": 1}
        )
        await manager.async_save_package(
            {"medication_id": medication["id"], "quantity": 5, "nickname": "Apollo"}
        )
        download = await manager.async_export_backup()
        await manager.async_delete_all_data("DELETE")
        self.assertEqual([], manager.data["medications"])

        counts = await manager.async_import_backup(json.loads(download["content"]))
        self.assertEqual(1, counts["medications"])
        self.assertEqual(1, counts["packages"])
        self.assertEqual("Backup medicine", manager.data["medications"][0]["name"])
        self.assertEqual(5, manager.data["medications"][0]["stock"])

    async def test_failed_backup_save_restores_previous_live_data(self) -> None:
        manager = manager_module.MedicationManager(FakeHass())
        await manager.async_save_medication(
            {"name": "Live medicine", "unit": "pieces", "low_stock_threshold": 1}
        )
        download = await manager.async_export_backup()
        payload = json.loads(download["content"])
        payload["data"]["medications"][0]["name"] = "Imported medicine"
        previous = manager.data

        with (
            patch.object(
                manager, "_changed", AsyncMock(side_effect=RuntimeError("save failed"))
            ),
            self.assertRaisesRegex(RuntimeError, "save failed"),
        ):
            await manager.async_import_backup(payload)

        self.assertIs(previous, manager.data)
        self.assertEqual("Live medicine", manager.data["medications"][0]["name"])

    async def test_multi_medication_booking_is_atomic(self) -> None:
        manager = self.manager_with_occurrence(second_stock=0.5)
        with self.assertRaises(ValueError):
            await manager.async_record_intake("ticket", {"a": 1, "b": 1})
        self.assertEqual(
            [10.0, 0.5], [item["stock"] for item in manager.data["medications"]]
        )
        self.assertEqual(
            [0.0, 0.0],
            [item["taken_dose"] for item in manager.data["occurrences"][0]["items"]],
        )

    async def test_completed_action_is_idempotent(self) -> None:
        manager = self.manager_with_occurrence(second_stock=10)
        await manager.async_record_intake("ticket")
        await manager.async_record_intake("ticket")
        self.assertEqual(
            [9.0, 9.0], [item["stock"] for item in manager.data["medications"]]
        )
        self.assertEqual("taken", manager.data["occurrences"][0]["status"])

    async def test_saved_medication_stock_is_always_derived_from_packages(self) -> None:
        manager = self.manager_with_occurrence(second_stock=10)
        manager.data["packages"] = [
            {
                "id": "box",
                "medication_id": "a",
                "nickname": "Apollo",
                "remaining_quantity": 4.5,
            }
        ]
        updated = await manager.async_save_medication(
            {"id": "a", "name": "A", "stock": 999, "low_stock_threshold": 2}
        )
        created = await manager.async_save_medication(
            {"name": "C", "stock": 999, "low_stock_threshold": 1}
        )
        self.assertEqual(4.5, updated["stock"])
        self.assertEqual(0, created["stock"])
        self.assertEqual("packages", updated["stock_mode"])
        self.assertEqual("packages", created["stock_mode"])

    def test_normalizer_ignores_supplied_stock(self) -> None:
        medication = models_module.normalize_medication({"name": "A", "stock": "nan"})
        self.assertEqual(0, medication["stock"])
        self.assertEqual("packages", medication["stock_mode"])

    def test_reminder_accepts_only_notify_services_and_scripts(self) -> None:
        settings = models_module.normalize_reminder(
            {"notify_services": ["notify.phone"], "scripts": ["script.chime"]}
        )
        self.assertEqual(["notify.phone"], settings["notify_services"])
        for target in (
            "homeassistant.restart",
            "hassio.host_shutdown",
            "notify",
            "notify.",
            "notify.phone; x",
            "persistent_notification.create",
        ):
            with self.subTest(target=target), self.assertRaises(ValueError):
                models_module.normalize_reminder({"notify_services": [target]})
        for script in ("homeassistant.restart", "all", "script.", "light.kitchen"):
            with self.subTest(script=script), self.assertRaises(ValueError):
                models_module.normalize_reminder({"scripts": [script]})

    async def test_notify_skips_stored_targets_outside_notify(self) -> None:
        manager = self.manager_with_occurrence(second_stock=10)
        settings = {
            "notify_services": ["homeassistant.restart", "notify.phone"],
            "scripts": ["all", "script.chime"],
        }
        await manager._async_notify(
            settings, "Plan", manager.data["occurrences"][0]
        )
        self.assertEqual(
            [("notify", "phone"), ("script", "turn_on")],
            [call[:2] for call in manager.hass.services.calls],
        )
        self.assertEqual(
            {"entity_id": "script.chime"}, manager.hass.services.calls[1][2]
        )

    async def test_notification_payload_uses_configured_language(self) -> None:
        manager = self.manager_with_occurrence(second_stock=10)
        manager.hass.config.language = "de-DE"
        regimen = {
            "name": "Mittagsplan",
            "notify_services": ["notify.phone"],
            "scripts": [],
        }
        await manager._async_notify(
            regimen, regimen["name"], manager.data["occurrences"][0]
        )
        payload = manager.hass.services.calls[0][2]
        self.assertEqual("Medikamenteneinnahme", payload["title"])
        self.assertEqual("Alles genommen", payload["data"]["actions"][0]["title"])

    async def test_notification_payload_defaults_to_english(self) -> None:
        manager = self.manager_with_occurrence(second_stock=10)
        manager.hass.config.language = "fr"
        regimen = {
            "name": "Lunch schedule",
            "notify_services": ["notify.phone"],
            "scripts": [],
        }
        await manager._async_notify(
            regimen, regimen["name"], manager.data["occurrences"][0]
        )
        payload = manager.hass.services.calls[0][2]
        self.assertEqual("Medication intake", payload["title"])
        self.assertEqual("Mark all taken", payload["data"]["actions"][0]["title"])

    async def test_package_stock_uses_earliest_expiry_across_packages(self) -> None:
        manager = self.manager_with_occurrence(second_stock=10)
        manager.data["medications"] = [
            {
                "id": "a",
                "name": "A",
                "stock": 2.0,
                "stock_mode": "packages",
                "low_stock_threshold": 0,
            }
        ]
        manager.data["packages"] = [
            {
                "id": "late",
                "medication_id": "a",
                "nickname": "Nova",
                "lot_number": "L2",
                "expires_on": "2027-06-01",
                "initial_quantity": 1.5,
                "remaining_quantity": 1.5,
                "created_at": "2026-01-02T00:00:00+00:00",
                "external_code": "",
            },
            {
                "id": "early",
                "medication_id": "a",
                "nickname": "Sunny",
                "lot_number": "L1",
                "expires_on": "2026-12-01",
                "initial_quantity": 0.5,
                "remaining_quantity": 0.5,
                "created_at": "2026-01-01T00:00:00+00:00",
                "external_code": "",
            },
        ]
        manager.data["occurrences"][0]["items"] = [
            {
                "medication_id": "a",
                "planned_dose": 1.0,
                "taken_dose": 0.0,
                "allocations": [],
            }
        ]
        await manager.async_record_intake("ticket")
        item = manager.data["occurrences"][0]["items"][0]
        self.assertEqual(
            [("early", 0.5), ("late", 0.5)],
            [(part["package_id"], part["amount"]) for part in item["allocations"]],
        )
        self.assertEqual(
            [1.0, 0.0], [p["remaining_quantity"] for p in manager.data["packages"]]
        )
        self.assertEqual(1.0, manager.data["medications"][0]["stock"])

    async def test_unplanned_intake_uses_same_package_allocation(self) -> None:
        manager = self.manager_with_occurrence(second_stock=10)
        result = await manager.async_record_unplanned_intake(
            [{"medication_id": "a", "dose": 2.5}], user_id="user"
        )
        self.assertTrue(result["unplanned"])
        self.assertEqual("taken", result["status"])
        self.assertEqual(7.5, manager.data["medications"][0]["stock"])
        self.assertEqual(
            [("base_a", 2.5)],
            [
                (part["package_id"], part["amount"])
                for part in result["items"][0]["allocations"]
            ],
        )

    async def test_postpone_interval_moves_anchor_and_current_ticket(self) -> None:
        manager = self.manager_with_occurrence(second_stock=10)
        manager.data["regimens"] = [
            {
                "id": "plan",
                "name": "Every three days",
                "active": True,
                "schedule": {
                    "type": "interval",
                    "every_days": 3,
                    "start_date": "2026-08-31",
                    "time": "13:00",
                },
            }
        ]
        fixed = datetime.fromisoformat("2026-08-31T14:00:00+02:00")
        with patch.object(manager_module.dt_util, "now", return_value=fixed):
            result = await manager.async_postpone_interval("ticket")
        # Compare the instant, not its local rendering, so the assertion holds
        # in every machine timezone.
        self.assertEqual(
            datetime.fromisoformat("2026-09-01T13:00:00+02:00"),
            datetime.fromisoformat(result["scheduled_at"]),
        )
        self.assertEqual(
            "2026-09-01", manager.data["regimens"][0]["schedule"]["start_date"]
        )


class ReminderLoopTests(unittest.IsolatedAsyncioTestCase):
    """Cover reminder throttling, snoozing and the missed-intake timeout."""

    def build(self, **regimen_overrides):
        manager = manager_module.MedicationManager(FakeHass())
        now = datetime.now().astimezone()
        regimen = {
            "id": "plan",
            "name": "Morning",
            "active": True,
            "items": [{"medication_id": "a", "dose": 1.0}],
            "schedule": {"type": "weekly", "days": {}},
            "notify_services": ["notify.phone"],
            "scripts": [],
            "repeat_minutes": 30,
            "reminder_window_minutes": 0,
            "auto_miss_after_minutes": 0,
            "created_at": (now - timedelta(days=1)).isoformat(),
        }
        regimen.update(regimen_overrides)
        manager.data = {
            "medications": [
                {
                    "id": "a",
                    "name": "A",
                    "unit": "pieces",
                    "stock": 10.0,
                    "stock_mode": "packages",
                    "low_stock_threshold": 2.0,
                }
            ],
            "packages": [],
            "regimens": [regimen],
            "occurrences": [],
            "last_generated_at": (now - timedelta(minutes=1)).isoformat(),
        }
        return manager, now

    @staticmethod
    def ticket(now, minutes_ago, **overrides):
        occurrence = {
            "id": "ticket",
            "regimen_id": "plan",
            "regimen_name": "Morning",
            "unplanned": False,
            "scheduled_at": (now - timedelta(minutes=minutes_ago)).isoformat(),
            "status": "pending",
            "items": [
                {
                    "medication_id": "a",
                    "planned_dose": 1.0,
                    "taken_dose": 0.0,
                    "allocations": [],
                }
            ],
            "taken_at": None,
            "snoozed_until": None,
            "last_reminded_at": None,
            "reminders_sent": 0,
            "completed_by": None,
        }
        occurrence.update(overrides)
        return occurrence

    async def test_reminder_window_stops_notification_spam(self) -> None:
        manager, now = self.build(reminder_window_minutes=60)
        manager.data["occurrences"] = [self.ticket(now, 180)]
        await manager._async_tick(now)
        self.assertEqual([], manager.hass.services.calls)
        self.assertEqual(0, manager.data["occurrences"][0]["reminders_sent"])

    async def test_reminder_is_sent_inside_the_window(self) -> None:
        manager, now = self.build(reminder_window_minutes=60)
        manager.data["occurrences"] = [self.ticket(now, 5)]
        await manager._async_tick(now)
        self.assertEqual(1, len(manager.hass.services.calls))
        self.assertEqual(1, manager.data["occurrences"][0]["reminders_sent"])

    async def test_expired_snooze_reminds_before_the_repeat_interval(self) -> None:
        manager, now = self.build(repeat_minutes=240)
        manager.data["occurrences"] = [
            self.ticket(
                now,
                60,
                last_reminded_at=(now - timedelta(minutes=10)).isoformat(),
                snoozed_until=(now - timedelta(minutes=1)).isoformat(),
                reminders_sent=1,
            )
        ]
        await manager._async_tick(now)
        self.assertEqual(1, len(manager.hass.services.calls))
        self.assertIsNone(manager.data["occurrences"][0]["snoozed_until"])
        self.assertEqual(2, manager.data["occurrences"][0]["reminders_sent"])

    async def test_repeat_interval_throttles_without_snooze(self) -> None:
        manager, now = self.build(repeat_minutes=240)
        manager.data["occurrences"] = [
            self.ticket(
                now, 60, last_reminded_at=(now - timedelta(minutes=10)).isoformat()
            )
        ]
        await manager._async_tick(now)
        self.assertEqual([], manager.hass.services.calls)

    async def test_auto_miss_closes_abandoned_intakes(self) -> None:
        manager, now = self.build(auto_miss_after_minutes=60)
        manager.data["occurrences"] = [self.ticket(now, 120)]
        await manager._async_tick(now)
        occurrence = manager.data["occurrences"][0]
        self.assertEqual("missed", occurrence["status"])
        self.assertEqual([], manager.hass.services.calls)
        self.assertEqual(10.0, manager.data["medications"][0]["stock"])
        self.assertIn(
            "medreminder_missed",
            [event for event, _data in manager.hass.bus.events],
        )

    async def test_an_intake_open_for_a_month_is_closed_as_missed(self) -> None:
        # Without a miss timeout an intake used to stay open forever.
        manager, now = self.build()
        manager.data["occurrences"] = [self.ticket(now, 31 * 24 * 60)]
        await manager._async_tick(now)
        self.assertEqual("missed", manager.data["occurrences"][0]["status"])

    def test_the_calendar_answers_at_most_a_year(self) -> None:
        manager, now = self.build(
            schedule={"type": "weekly", "days": {str(day): ["08:00"] for day in range(7)}}
        )
        events = manager.planned_events(now, now + timedelta(days=3650))
        self.assertTrue(events)
        latest = max(event["start"] for event in events)
        self.assertLessEqual(latest, now + timedelta(days=367))

    async def test_auto_miss_leaves_future_intakes_untouched(self) -> None:
        manager, now = self.build(auto_miss_after_minutes=60)
        manager.data["occurrences"] = [self.ticket(now, -30)]
        await manager._async_tick(now)
        self.assertEqual("pending", manager.data["occurrences"][0]["status"])

    async def test_editing_a_plan_drops_untouched_future_tickets(self) -> None:
        manager, now = self.build()
        manager.data["occurrences"] = [
            self.ticket(now, 60, id="past"),
            self.ticket(now, -60, id="future"),
            self.ticket(
                now,
                -120,
                id="future_touched",
                status="partial",
                items=[
                    {
                        "medication_id": "a",
                        "planned_dose": 2.0,
                        "taken_dose": 1.0,
                        "allocations": [],
                    }
                ],
            ),
        ]
        await manager.async_save_regimen(
            {
                "id": "plan",
                "name": "Evening",
                "items": [{"medication_id": "a", "dose": 1}],
                "schedule": {"type": "weekly", "days": {"0": ["20:00"]}},
            }
        )
        self.assertEqual(
            ["past", "future_touched"],
            [item["id"] for item in manager.data["occurrences"]],
        )
        self.assertEqual("Evening", manager.data["occurrences"][0]["regimen_name"])


class DashboardMetricTests(unittest.IsolatedAsyncioTestCase):
    """Cover the derived values that dashboards and entities rely on."""

    def build(self):
        manager = manager_module.MedicationManager(FakeHass())
        manager.data = {
            "medications": [
                {
                    "id": "a",
                    "name": "A",
                    "unit": "pieces",
                    "stock": 20.0,
                    "stock_mode": "packages",
                    "low_stock_threshold": 2.0,
                }
            ],
            "packages": [],
            "regimens": [
                {
                    "id": "plan",
                    "name": "Twice daily",
                    "active": True,
                    "items": [{"medication_id": "a", "dose": 1.0}],
                    "schedule": {
                        "type": "weekly",
                        "days": {str(day): ["08:00", "20:00"] for day in range(7)},
                    },
                    "notify_services": [],
                    "scripts": [],
                    "repeat_minutes": 30,
                    "reminder_window_minutes": 180,
                    "auto_miss_after_minutes": 0,
                }
            ],
            "occurrences": [],
            "last_generated_at": None,
        }
        return manager

    @staticmethod
    def history_entry(identifier, status, taken, planned=1.0):
        moment = (datetime.now().astimezone() - timedelta(days=1)).isoformat()
        return {
            "id": identifier,
            "regimen_id": "plan",
            "regimen_name": "Twice daily",
            "unplanned": False,
            "scheduled_at": moment,
            "status": status,
            "taken_at": moment,
            "items": [
                {
                    "medication_id": "a",
                    "planned_dose": planned,
                    "taken_dose": taken,
                    "allocations": [],
                }
            ],
        }

    def test_days_of_supply_uses_the_planned_daily_amount(self) -> None:
        manager = self.build()
        self.assertEqual(2.0, manager.daily_consumption("a"))
        self.assertEqual(10.0, manager.days_of_supply("a"))

    def test_days_of_supply_is_unknown_without_an_active_plan(self) -> None:
        manager = self.build()
        manager.data["regimens"][0]["active"] = False
        self.assertEqual(0.0, manager.daily_consumption("a"))
        self.assertIsNone(manager.days_of_supply("a"))

    def test_adherence_counts_partial_intakes_as_half(self) -> None:
        manager = self.build()
        manager.data["occurrences"] = [
            self.history_entry("1", "taken", 1.0),
            self.history_entry("2", "taken", 0.5),
            self.history_entry("3", "skipped", 0.0),
            self.history_entry("4", "missed", 0.0),
        ]
        adherence = manager.adherence()
        self.assertEqual(4, adherence["total"])
        self.assertEqual(1, adherence["taken"])
        self.assertEqual(1, adherence["partial"])
        self.assertEqual(1, adherence["skipped"])
        self.assertEqual(1, adherence["missed"])
        self.assertEqual(37.5, adherence["rate"])

    def build_with_two_medications(self):
        """Return a manager with one due intake of two medications."""
        manager = self.build()
        multi = manager.data["medications"][0]
        manager.data["medications"].append({**multi, "id": "b", "name": "B"})
        manager.data["packages"] = [
            {
                "id": f"box_{medication_id}",
                "medication_id": medication_id,
                "nickname": medication_id,
                "expires_on": None,
                "initial_quantity": 20.0,
                "remaining_quantity": 20.0,
            }
            for medication_id in ("a", "b")
        ]
        due = datetime.now().astimezone() - timedelta(minutes=30)
        manager.data["occurrences"] = [
            {
                "id": "ticket",
                "regimen_id": "plan",
                "regimen_name": "Twice daily",
                "unplanned": False,
                "scheduled_at": due.isoformat(),
                "status": "pending",
                "taken_at": None,
                "snoozed_until": None,
                "items": [
                    {
                        "medication_id": medication_id,
                        "planned_dose": 1.0,
                        "taken_dose": 0,
                        "allocations": [],
                    }
                    for medication_id in ("a", "b")
                ],
            }
        ]
        return manager

    async def test_taking_one_of_two_medications_is_history_at_once(self) -> None:
        manager = self.build_with_two_medications()
        await manager.async_record_intake("ticket", {"a": 1})
        entry = manager.snapshot()["occurrences"][0]
        self.assertEqual("partial", entry["status"])
        self.assertEqual("partial", entry["outcome"])
        self.assertEqual(entry["items"][0]["taken_at"], entry["last_dose_at"])
        self.assertNotIn("outcome", manager.data["occurrences"][0])
        # The rest can still be taken, so it is not judged yet.
        self.assertEqual(0, manager.adherence()["total"])

    async def test_skipping_or_missing_the_rest_keeps_what_was_taken(self) -> None:
        async def skip(manager):
            await manager.async_skip("ticket")

        async def miss(manager):
            manager.data["regimens"][0]["auto_miss_after_minutes"] = 60
            await manager._async_tick(
                datetime.now().astimezone() + timedelta(minutes=45)
            )

        for status, close in (("skipped", skip), ("missed", miss)):
            with self.subTest(status=status):
                manager = self.build_with_two_medications()
                await manager.async_record_intake("ticket", {"a": 1})
                dose_at = manager.data["occurrences"][0]["items"][0]["taken_at"]
                await close(manager)
                entry = manager.snapshot()["occurrences"][0]
                self.assertEqual(status, entry["status"])
                self.assertEqual("partial", entry["outcome"])
                self.assertEqual(dose_at, entry["last_dose_at"])
                adherence = manager.adherence()
                self.assertEqual(1, adherence["partial"])
                self.assertEqual(0, adherence[status])
                self.assertEqual(50.0, adherence["rate"])

    async def test_skipping_everything_is_no_intake(self) -> None:
        manager = self.build_with_two_medications()
        await manager.async_skip("ticket")
        entry = manager.snapshot()["occurrences"][0]
        self.assertEqual("skipped", entry["outcome"])
        self.assertIsNone(entry["last_dose_at"])

    async def test_deleting_a_plan_keeps_doses_already_taken(self) -> None:
        manager = self.build_with_two_medications()
        untouched = {**manager.data["occurrences"][0], "id": "untouched"}
        untouched["items"] = [dict(item) for item in untouched["items"]]
        manager.data["occurrences"].append(untouched)
        await manager.async_record_intake("ticket", {"a": 1})
        await manager.async_delete_regimen("plan")
        entries = manager.snapshot()["occurrences"]
        self.assertEqual(["ticket"], [entry["id"] for entry in entries])
        self.assertEqual("skipped", entries[0]["status"])
        self.assertEqual("partial", entries[0]["outcome"])
        self.assertEqual([], manager.open_occurrences())

    def test_adherence_ignores_unplanned_intakes(self) -> None:
        manager = self.build()
        entry = self.history_entry("u", "taken", 1.0)
        entry["unplanned"] = True
        manager.data["occurrences"] = [entry]
        self.assertEqual(0, manager.adherence()["total"])
        self.assertIsNone(manager.adherence()["rate"])


class AdHocIntakeTests(unittest.IsolatedAsyncioTestCase):
    """One-off intakes planned by automations."""

    def build(self):
        manager = manager_module.MedicationManager(FakeHass())
        now = datetime.now().astimezone()
        manager.data = {
            "medications": [
                {
                    "id": "a1b2", "name": "Magnesium", "unit": "Kapseln",
                    "stock": 20.0, "stock_mode": "packages",
                    "low_stock_threshold": 2.0, "scan_code": "med23456",
                },
                {
                    "id": "c3d4", "name": "Zink", "unit": "Tabletten",
                    "stock": 10.0, "stock_mode": "packages",
                    "low_stock_threshold": 2.0, "scan_code": "med23457",
                },
            ],
            "packages": [
                {
                    "id": "pkg", "medication_id": "a1b2", "nickname": "Base",
                    "lot_number": "", "expires_on": None, "external_code": "",
                    "initial_quantity": 20.0, "remaining_quantity": 20.0,
                    "created_at": now.isoformat(),
                }
            ],
            "regimens": [],
            "occurrences": [],
            "last_generated_at": (now - timedelta(minutes=1)).isoformat(),
        }
        return manager, now

    async def test_medication_is_resolved_by_name(self) -> None:
        manager, now = self.build()
        result = await manager.async_schedule_intake(
            [{"medication": "magnesium", "dose": 2}],
            now + timedelta(hours=6),
            reason="Sport",
        )
        self.assertTrue(result["ad_hoc"])
        self.assertEqual("Sport", result["regimen_name"])
        self.assertEqual("Sport", result["reason"])
        self.assertEqual("a1b2", result["items"][0]["medication_id"])
        self.assertEqual(2.0, result["items"][0]["planned_dose"])
        self.assertRegex(result["scan_code"], r"^med[A-Z2-9]{5}$")

    async def test_medication_is_resolved_by_scan_code(self) -> None:
        manager, now = self.build()
        result = await manager.async_schedule_intake(
            [{"medication": "med23457", "dose": 1}], now + timedelta(hours=1)
        )
        self.assertEqual("c3d4", result["items"][0]["medication_id"])
        self.assertEqual("Zink", result["regimen_name"])

    async def test_unknown_medication_is_rejected(self) -> None:
        manager, now = self.build()
        with self.assertRaises(ValueError):
            await manager.async_schedule_intake(
                [{"medication": "Kalium", "dose": 1}], now + timedelta(hours=1)
            )

    async def test_ambiguous_medication_name_is_rejected(self) -> None:
        manager, now = self.build()
        manager.data["medications"][1]["name"] = "Magnesium"
        with self.assertRaises(ValueError):
            await manager.async_schedule_intake(
                [{"medication": "Magnesium", "dose": 1}], now + timedelta(hours=1)
            )

    async def test_reference_reschedules_instead_of_duplicating(self) -> None:
        manager, now = self.build()
        first = await manager.async_schedule_intake(
            [{"medication_id": "a1b2", "dose": 2}],
            now + timedelta(hours=6),
            reason="Sport",
            reference="gym-today",
        )
        second = await manager.async_schedule_intake(
            [{"medication_id": "a1b2", "dose": 3}],
            now + timedelta(hours=8),
            reason="Sport",
            reference="gym-today",
        )
        self.assertEqual(1, len(manager.data["occurrences"]))
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["scan_code"], second["scan_code"])
        self.assertEqual(3.0, manager.data["occurrences"][0]["items"][0]["planned_dose"])

    async def test_a_different_reference_adds_a_second_intake(self) -> None:
        manager, now = self.build()
        await manager.async_schedule_intake(
            [{"medication_id": "a1b2", "dose": 1}],
            now + timedelta(hours=6), reference="monday",
        )
        await manager.async_schedule_intake(
            [{"medication_id": "a1b2", "dose": 1}],
            now + timedelta(hours=7), reference="tuesday",
        )
        self.assertEqual(2, len(manager.data["occurrences"]))

    async def test_a_resolved_intake_is_not_reused_by_its_reference(self) -> None:
        manager, now = self.build()
        first = await manager.async_schedule_intake(
            [{"medication_id": "a1b2", "dose": 1}],
            now - timedelta(minutes=5), reference="gym-today",
        )
        await manager.async_record_intake(first["id"])
        await manager.async_schedule_intake(
            [{"medication_id": "a1b2", "dose": 1}],
            now + timedelta(hours=6), reference="gym-today",
        )
        self.assertEqual(2, len(manager.data["occurrences"]))

    async def test_scheduling_too_far_ahead_is_rejected(self) -> None:
        manager, now = self.build()
        with self.assertRaises(ValueError):
            await manager.async_schedule_intake(
                [{"medication_id": "a1b2", "dose": 1}], now + timedelta(days=400)
            )

    async def test_duplicate_medication_is_rejected(self) -> None:
        manager, now = self.build()
        with self.assertRaises(ValueError):
            await manager.async_schedule_intake(
                [
                    {"medication_id": "a1b2", "dose": 1},
                    {"medication": "Magnesium", "dose": 2},
                ],
                now + timedelta(hours=1),
            )

    async def test_one_off_intake_reminds_with_its_own_settings(self) -> None:
        manager, now = self.build()
        await manager.async_schedule_intake(
            [{"medication_id": "a1b2", "dose": 2}],
            now - timedelta(minutes=5),
            reason="Sport",
            reminder={"notify_services": ["notify.phone"], "repeat_minutes": 30},
        )
        await manager._async_tick(now)
        self.assertEqual(1, len(manager.hass.services.calls))
        message = manager.hass.services.calls[0][2]["message"]
        self.assertIn("Magnesium", message)
        self.assertIn("Sport", message)
        self.assertEqual(1, manager.data["occurrences"][0]["reminders_sent"])

    async def test_one_off_intake_without_targets_stays_silent(self) -> None:
        manager, now = self.build()
        await manager.async_schedule_intake(
            [{"medication_id": "a1b2", "dose": 2}], now - timedelta(minutes=5)
        )
        await manager._async_tick(now)
        self.assertEqual([], manager.hass.services.calls)
        self.assertEqual("pending", manager.data["occurrences"][0]["status"])

    async def test_one_off_intake_can_expire_as_missed(self) -> None:
        manager, now = self.build()
        await manager.async_schedule_intake(
            [{"medication_id": "a1b2", "dose": 2}],
            now - timedelta(minutes=90),
            reminder={"auto_miss_after_minutes": 60},
        )
        await manager._async_tick(now)
        self.assertEqual("missed", manager.data["occurrences"][0]["status"])
        self.assertEqual(20.0, manager.data["medications"][0]["stock"])

    async def test_one_off_intake_deducts_stock_when_recorded(self) -> None:
        manager, now = self.build()
        planned = await manager.async_schedule_intake(
            [{"medication_id": "a1b2", "dose": 2}], now - timedelta(minutes=5)
        )
        await manager.async_record_intake(planned["id"])
        self.assertEqual("taken", manager.data["occurrences"][0]["status"])
        self.assertEqual(18.0, manager.data["medications"][0]["stock"])

    async def test_cancelling_removes_the_intake_without_history(self) -> None:
        manager, now = self.build()
        planned = await manager.async_schedule_intake(
            [{"medication_id": "a1b2", "dose": 2}],
            now + timedelta(hours=6), reference="gym-today",
        )
        result = await manager.async_cancel_intake(reference="gym-today")
        self.assertEqual(planned["id"], result["occurrence_id"])
        self.assertEqual([], manager.data["occurrences"])

    async def test_cancelling_a_scheduled_intake_is_rejected(self) -> None:
        manager, now = self.build()
        manager.data["occurrences"] = [
            {
                "id": "ticket", "regimen_id": "plan", "regimen_name": "Morgens",
                "unplanned": False, "ad_hoc": False,
                "scheduled_at": now.isoformat(), "status": "pending",
                "items": [
                    {
                        "medication_id": "a1b2", "planned_dose": 1.0,
                        "taken_dose": 0.0, "allocations": [],
                    }
                ],
            }
        ]
        with self.assertRaises(ValueError):
            await manager.async_cancel_intake("ticket")
        self.assertEqual(1, len(manager.data["occurrences"]))

    async def test_cancelling_a_partially_taken_intake_is_rejected(self) -> None:
        manager, now = self.build()
        planned = await manager.async_schedule_intake(
            [{"medication_id": "a1b2", "dose": 2}], now - timedelta(minutes=5)
        )
        await manager.async_record_intake(planned["id"], {"a1b2": 1})
        with self.assertRaises(ValueError):
            await manager.async_cancel_intake(planned["id"])

    async def test_one_off_intakes_appear_in_the_calendar(self) -> None:
        manager, now = self.build()
        await manager.async_schedule_intake(
            [{"medication_id": "a1b2", "dose": 2}],
            now + timedelta(hours=6), reason="Sport", title="Nach dem Sport",
        )
        events = manager.planned_events(now, now + timedelta(days=1))
        self.assertEqual(1, len(events))
        self.assertEqual("Nach dem Sport", events[0]["summary"])
        self.assertIn("Magnesium", events[0]["description"])
        self.assertEqual("Sport", events[0]["instructions"])

    async def test_one_off_intakes_count_towards_adherence(self) -> None:
        manager, now = self.build()
        planned = await manager.async_schedule_intake(
            [{"medication_id": "a1b2", "dose": 2}], now - timedelta(minutes=5)
        )
        await manager.async_record_intake(planned["id"])
        adherence = manager.adherence()
        self.assertEqual(1, adherence["total"])
        self.assertEqual(100.0, adherence["rate"])


class IntakeTimeResolutionTests(unittest.TestCase):
    """The mutually exclusive time options of the schedule_intake action."""

    def setUp(self) -> None:
        self.now = datetime(2026, 9, 2, 14, 30, tzinfo=timezone(timedelta(hours=2)))

    def resolve(self, data):
        return models_module.resolve_intake_time(data, self.now)

    def test_absolute_datetime_is_kept(self) -> None:
        target = self.now + timedelta(hours=5)
        self.assertEqual(target, self.resolve({"scheduled_at": target}))

    def test_naive_datetime_is_read_as_local(self) -> None:
        value = self.resolve({"scheduled_at": datetime(2026, 9, 2, 20, 0)})
        self.assertEqual("2026-09-02T20:00:00+02:00", value.isoformat())

    def test_offset_is_relative_to_now(self) -> None:
        self.assertEqual(self.now + timedelta(minutes=90), self.resolve({"in_minutes": 90}))

    def test_time_later_today_stays_today(self) -> None:
        value = self.resolve({"time": "20:00"})
        self.assertEqual("2026-09-02T20:00:00+02:00", value.isoformat())

    def test_time_already_passed_moves_to_tomorrow(self) -> None:
        value = self.resolve({"time": "08:00"})
        self.assertEqual("2026-09-03T08:00:00+02:00", value.isoformat())

    def test_an_explicit_date_is_never_moved(self) -> None:
        value = self.resolve({"time": "08:00", "date": "2026-09-02"})
        self.assertEqual("2026-09-02T08:00:00+02:00", value.isoformat())

    def test_without_any_option_the_intake_is_due_now(self) -> None:
        self.assertEqual(self.now, self.resolve({}))


class NicknameUniquenessTests(unittest.IsolatedAsyncioTestCase):
    """A nickname has to point at exactly one open package."""

    def build(self):
        manager = manager_module.MedicationManager(FakeHass())
        manager.data = {
            "medications": [
                {"id": "a", "name": "A", "unit": "pieces", "stock": 0.0,
                 "stock_mode": "packages", "low_stock_threshold": 0.0},
                {"id": "b", "name": "B", "unit": "pieces", "stock": 0.0,
                 "stock_mode": "packages", "low_stock_threshold": 0.0},
            ],
            "packages": [], "regimens": [], "occurrences": [],
            "last_generated_at": None,
        }
        return manager

    async def test_the_same_name_is_refused_across_medications(self) -> None:
        manager = self.build()
        created = await manager.async_save_package(
            {"medication_id": "a", "quantity": 5, "nickname": "Amber"}
        )
        self.assertEqual("Amber", created["nickname"])
        with self.assertRaises(ValueError):
            await manager.async_save_package(
                {"medication_id": "b", "quantity": 5, "nickname": "amber"}
            )

    async def test_automatic_names_never_repeat(self) -> None:
        manager = self.build()
        names = []
        for _ in range(12):
            created = await manager.async_save_package(
                {"medication_id": "a", "quantity": 5, "nickname": ""}
            )
            names.append(created["nickname"])
        self.assertEqual(len(names), len({name.casefold() for name in names}))

    async def test_an_empty_package_releases_its_name(self) -> None:
        manager = self.build()
        await manager.async_save_package(
            {"medication_id": "a", "quantity": 5, "nickname": "Amber"}
        )
        # Use it up: the stored package is what counts, not the returned copy.
        manager.data["packages"][0]["remaining_quantity"] = 0
        reused = await manager.async_save_package(
            {"medication_id": "b", "quantity": 5, "nickname": "Amber"}
        )
        self.assertEqual("Amber", reused["nickname"])

    def test_the_upgrade_numbers_duplicate_names(self) -> None:
        data = migrations_module.ensure_current_data(
            {
                "medications": [],
                "packages": [
                    {"id": "1", "medication_id": "a", "nickname": "Amber",
                     "remaining_quantity": 5, "initial_quantity": 5},
                    {"id": "2", "medication_id": "b", "nickname": "Amber",
                     "remaining_quantity": 5, "initial_quantity": 5},
                    {"id": "3", "medication_id": "c", "nickname": "Amber",
                     "remaining_quantity": 0, "initial_quantity": 5},
                ],
                "regimens": [], "occurrences": [],
            }
        )
        names = [package["nickname"] for package in data["packages"]]
        self.assertEqual(["Amber", "Amber 2", "Amber"], names)


if __name__ == "__main__":
    unittest.main()
