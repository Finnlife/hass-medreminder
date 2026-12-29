"""What the HTTP API tells a client about medications and intakes.

The stored records carry internals such as reminder bookkeeping. A client gets
a smaller, documented view instead, so storage can change without breaking it.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.util import dt as dt_util

from .const import (
    CLOSED_STATUSES,
    OPEN_STATUSES,
    RECENT_INTAKE_HOURS,
    SCAN_EARLY_MINUTES,
)
from .errors import RequestError
from .product_codes import ProductCode, parse_product_code
from .scan_codes import SCAN_CODE_PATTERN, SCAN_CODE_PREFIX

if TYPE_CHECKING:
    from .manager import MedicationManager

Record = dict[str, Any]


def intake_view(manager: MedicationManager, occurrence: Record) -> Record:
    """Describe one intake, with the boxes its open doses should come from."""
    is_open = occurrence["status"] in OPEN_STATUSES
    items = []
    for item in occurrence["items"]:
        medication = manager.find("medications", item["medication_id"]) or {}
        remaining = round(item["planned_dose"] - item["taken_dose"], 3)
        items.append(
            {
                "medication_id": item["medication_id"],
                "name": medication.get("name"),
                "strength": medication.get("strength", ""),
                "unit": medication.get("unit", ""),
                "planned_dose": item["planned_dose"],
                "taken_dose": item["taken_dose"],
                "remaining_dose": remaining,
                "take_from": [
                    {
                        "package_id": part["package_id"],
                        "nickname": part["nickname"],
                        "amount": part["amount"],
                    }
                    for part in (
                        manager.package_plan(
                            item["medication_id"], remaining, strict=False
                        )
                        if is_open
                        else ()
                    )
                ],
            }
        )
    due_ids = {entry["id"] for entry in manager.due_occurrences()} if is_open else ()
    return {
        "id": occurrence["id"],
        "title": occurrence.get("regimen_name"),
        "reason": occurrence.get("reason", ""),
        "note": occurrence.get("note", ""),
        "status": occurrence["status"],
        "unplanned": bool(occurrence.get("unplanned")),
        "due": occurrence["id"] in due_ids,
        "scheduled_at": occurrence["scheduled_at"],
        "snoozed_until": occurrence.get("snoozed_until"),
        "taken_at": occurrence.get("taken_at"),
        "scan_code": occurrence.get("scan_code"),
        "items": items,
    }


def package_view(package: Record) -> Record:
    """Describe one physical package."""
    return {
        "id": package["id"],
        "medication_id": package["medication_id"],
        "nickname": package["nickname"],
        "lot_number": package.get("lot_number", ""),
        "expires_on": package.get("expires_on"),
        "remaining_quantity": package["remaining_quantity"],
        "scan_code": package.get("scan_code"),
    }


def medication_view(manager: MedicationManager, medication: Record) -> Record:
    """Describe one medication and its packages, the one used first in front."""
    return {
        "id": medication["id"],
        "name": medication["name"],
        "manufacturer": medication.get("manufacturer", ""),
        "strength": medication.get("strength", ""),
        "form": medication.get("form", ""),
        "unit": medication["unit"],
        "stock": medication["stock"],
        "low_stock": medication["stock"] <= medication["low_stock_threshold"],
        "days_of_supply": manager.days_of_supply(medication["id"]),
        "scan_code": medication.get("scan_code"),
        "packages": [
            package_view(package)
            for package in manager.usable_packages(medication["id"])
        ],
    }


def recent_intakes(manager: MedicationManager, medication_id: str) -> list[Record]:
    """Return what was taken of one medication lately, the newest first.

    Someone who got no answer and scans the box again looks like a new intake.
    With this a client can ask before the same dose is recorded twice.
    """
    since = dt_util.now() - timedelta(hours=RECENT_INTAKE_HOURS)
    result = []
    for occurrence in manager.data["occurrences"]:
        for item in occurrence["items"]:
            taken_at = item.get("taken_at") or occurrence.get("taken_at")
            if (
                item["medication_id"] != medication_id
                or item["taken_dose"] <= 0
                or not taken_at
                or _local(taken_at) < since
            ):
                continue
            result.append(
                {
                    "intake_id": occurrence["id"],
                    "title": occurrence.get("regimen_name"),
                    "unplanned": bool(occurrence.get("unplanned")),
                    "status": occurrence["status"],
                    "taken_dose": item["taken_dose"],
                    "taken_at": taken_at,
                }
            )
    return sorted(result, key=lambda entry: _local(entry["taken_at"]), reverse=True)


def list_medications(manager: MedicationManager) -> Record:
    """Return every medication, for recording an unplanned intake."""
    return {
        "server_time": dt_util.now().isoformat(),
        "medications": [
            medication_view(manager, medication)
            for medication in sorted(
                manager.data["medications"], key=lambda item: item["name"].casefold()
            )
        ],
    }


def list_intakes(manager: MedicationManager) -> Record:
    """Return the open intakes, those closed today and what comes next."""
    now = dt_util.now()
    closed_today = [
        occurrence
        for occurrence in manager.data["occurrences"]
        if occurrence["status"] in CLOSED_STATUSES
        and _local(occurrence.get("taken_at") or occurrence["scheduled_at"]).date()
        == now.date()
    ]
    closed_today.sort(
        key=lambda item: _local(item.get("taken_at") or item["scheduled_at"]),
        reverse=True,
    )
    return {
        "server_time": now.isoformat(),
        "open": [intake_view(manager, item) for item in manager.open_occurrences()],
        "closed_today": [intake_view(manager, item) for item in closed_today],
        "upcoming": manager.upcoming(),
    }


def scan(manager: MedicationManager, value: str) -> Record:
    """Resolve a scanned code to what a client needs to record an intake.

    Nothing is recorded here: a scan only says what the box or label is, and
    which open intake it most likely belongs to.
    """
    text = value.strip()
    own_code = SCAN_CODE_PREFIX + text[len(SCAN_CODE_PREFIX) :].upper()
    if text[: len(SCAN_CODE_PREFIX)].lower() == SCAN_CODE_PREFIX and (
        SCAN_CODE_PATTERN.fullmatch(own_code)
    ):
        return _scan_own_code(manager, own_code)
    return _scan_product_code(manager, parse_product_code(text))


def _scan_own_code(manager: MedicationManager, code: str) -> Record:
    match = manager.find_by_scan_code(code)
    if match is None:
        raise RequestError("unknown_code", "Code does not belong to a medication")
    collection, record = match
    if collection == "occurrences":
        return {
            "kind": "intake",
            "server_time": dt_util.now().isoformat(),
            "medication": None,
            "package": None,
            "printed": None,
            "open_intakes": [intake_view(manager, record)],
            "suggested_intake_id": (
                record["id"] if record["status"] in OPEN_STATUSES else None
            ),
            "recent_intakes": [],
            "next_intake": None,
        }
    if collection == "packages":
        medication = manager.find("medications", record["medication_id"])
        if medication is None:
            raise RequestError("unknown_code", "Code does not belong to a medication")
        return _medication_result(manager, medication, record)
    return _medication_result(manager, record, None)


def _scan_product_code(manager: MedicationManager, code: ProductCode) -> Record:
    packages = [
        package
        for package in manager.data["packages"]
        if code.keys & parse_product_code(package.get("external_code", "")).keys
    ]
    medication_ids = {package["medication_id"] for package in packages} | {
        medication["id"]
        for medication in manager.data["medications"]
        if code.keys & parse_product_code(medication.get("barcode", "")).keys
    }
    if not medication_ids:
        raise RequestError("unknown_code", "Code does not belong to a medication")
    if len(medication_ids) > 1:
        # Guessing could record the wrong medication, so the user has to pick.
        raise RequestError("ambiguous_code", "Code belongs to several medications")
    medication = manager.find("medications", medication_ids.pop())
    if medication is None:
        raise RequestError("unknown_code", "Code does not belong to a medication")
    return _medication_result(
        manager, medication, _package_for(manager, medication, packages, code), code
    )


def _package_for(
    manager: MedicationManager,
    medication: Record,
    matching: list[Record],
    code: ProductCode,
) -> Record | None:
    """Return the scanned package, or None unless exactly one fits.

    Every box of a product carries the same EAN or PZN. Only the lot can tell
    them apart, so a package with another lot is not the scanned one.
    """
    lot = (code.lot_number or "").strip().casefold()
    candidates = [
        package
        for package in manager.data["packages"]
        if package["medication_id"] == medication["id"]
        and package["remaining_quantity"] > 0
    ]
    if lot:
        same_lot = [
            package
            for package in candidates
            if str(package.get("lot_number", "")).strip().casefold() == lot
        ]
        if same_lot:
            return same_lot[0] if len(same_lot) == 1 else None
        matching = [package for package in matching if not package.get("lot_number")]
    fitting = [package for package in matching if package in candidates]
    return fitting[0] if len(fitting) == 1 else None


def _medication_result(
    manager: MedicationManager,
    medication: Record,
    package: Record | None,
    code: ProductCode | None = None,
) -> Record:
    now = dt_util.now()
    intakes = [
        occurrence
        for occurrence in manager.open_occurrences()
        if any(
            item["medication_id"] == medication["id"]
            and item["planned_dose"] > item["taken_dose"]
            for item in occurrence["items"]
        )
    ]
    latest = now + timedelta(minutes=SCAN_EARLY_MINUTES)
    candidates = [item for item in intakes if _local(item["scheduled_at"]) <= latest]
    # The closest one wins, so a ticket forgotten yesterday does not take the
    # dose that is due now.
    suggested = min(
        candidates,
        key=lambda item: abs(_local(item["scheduled_at"]) - now),
        default=None,
    )
    return {
        "kind": "package" if package else "medication",
        "server_time": now.isoformat(),
        "medication": medication_view(manager, medication),
        "package": package_view(package) if package else None,
        "printed": (
            {
                "format": code.format,
                "gtin": code.gtin,
                "pzn": code.pzn,
                "lot_number": code.lot_number,
                "expires_on": code.expires_on,
                "serial": code.serial,
            }
            if code
            else None
        ),
        "open_intakes": [intake_view(manager, item) for item in intakes],
        "suggested_intake_id": suggested["id"] if suggested else None,
        "recent_intakes": recent_intakes(manager, medication["id"]),
        "next_intake": next(
            (
                item
                for item in manager.upcoming()
                if any(
                    entry["medication_id"] == medication["id"]
                    for entry in item["items"]
                )
            ),
            None,
        ),
    }


def _local(value: str) -> datetime:
    parsed = dt_util.parse_datetime(value)
    if parsed is None:
        raise ValueError("Invalid stored time")
    return dt_util.as_local(parsed)
