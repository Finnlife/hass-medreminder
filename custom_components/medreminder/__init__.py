"""Medication Reminder integration."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import voluptuous as vol
from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.util import dt as dt_util

from .cleanup import async_prune_registries, async_registry_signature
from .const import (
    DOMAIN,
    FRONTEND_CACHE_KEY,
    PANEL_STATIC_URL,
    PANEL_URL,
    PLATFORMS,
)
from .entity import service_device_info
from .http_api import async_register_http_api
from .legacy import async_check_legacy_folder, async_migrate_legacy_install
from .manager import MedicationManager
from .models import resolve_intake_time
from .printing import LabelPrinter
from .websocket import async_register_websocket_api

CARD_MODULE_URL = (
    f"{PANEL_STATIC_URL}/medreminder-card.js?v={FRONTEND_CACHE_KEY}"
)

SERVICES = (
    "record_intake",
    "record_unplanned_intake",
    "schedule_intake",
    "cancel_intake",
    "skip_intake",
    "snooze",
    "postpone_interval",
    "add_package",
    "delete_all_data",
)


def _panel_exists(hass: HomeAssistant) -> bool:
    """Return whether the panel is registered already.

    ``frontend.async_panel_exists`` only exists since Home Assistant 2026.5;
    before that the panels are looked up where the frontend keeps them.
    """
    if hasattr(frontend, "async_panel_exists"):
        return frontend.async_panel_exists(hass, PANEL_URL)
    return PANEL_URL in hass.data.get(frontend.DATA_PANELS, {})


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Medication Reminder from a config entry."""
    domain_data = hass.data.setdefault(DOMAIN, {"managers": {}, "printers": {}})
    domain_data.setdefault("printers", {})
    # Before the data is loaded: an install from before the domain rename brings
    # its data, entities and devices along.
    await async_migrate_legacy_install(hass, entry)
    await async_check_legacy_folder(hass)
    manager = MedicationManager(hass)
    # The medication devices hang below this one, linked by its registry id, so
    # it has to exist before any of them is created.
    manager.hub_device_id = (
        dr.async_get(hass)
        .async_get_or_create(config_entry_id=entry.entry_id, **service_device_info())
        .id
    )
    await manager.async_initialize()
    domain_data["managers"][entry.entry_id] = manager
    domain_data["printers"][entry.entry_id] = LabelPrinter(hass, entry.options)

    # Changing the printing options has to reach the panel, so reload the entry.
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))

    if not domain_data.get("api_registered"):
        async_register_websocket_api(hass)
        _register_services(hass)
        await hass.http.async_register_static_paths(
            [
                StaticPathConfig(
                    PANEL_STATIC_URL,
                    str(Path(__file__).parent / "frontend"),
                    cache_headers=False,
                )
            ]
        )
        # Loading the card module as an extra frontend script makes
        # `custom:medreminder-card` available without asking the user
        # to add a Lovelace resource by hand.
        frontend.add_extra_js_url(hass, CARD_MODULE_URL)
        domain_data["api_registered"] = True

    # Views cannot be removed, so unlike the rest they are not registered again
    # when the entry is reloaded.
    if not domain_data.get("http_registered"):
        async_register_http_api(hass)
        domain_data["http_registered"] = True

    if not _panel_exists(hass):
        await panel_custom.async_register_panel(
            hass=hass,
            webcomponent_name=f"{DOMAIN}-panel",
            frontend_url_path=PANEL_URL,
            module_url=(
                f"{PANEL_STATIC_URL}/medreminder-panel.js?v={FRONTEND_CACHE_KEY}"
            ),
            sidebar_title="Medications",
            sidebar_icon="mdi:pill-multiple",
            require_admin=False,
            config={},
        )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    signature = async_registry_signature(manager.data)

    @callback
    def prune_registries() -> None:
        nonlocal signature
        current = async_registry_signature(manager.data)
        if current == signature:
            return
        signature = current
        async_prune_registries(hass, entry.entry_id, manager.data)

    entry.async_on_unload(manager.async_add_listener(prune_registries))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    manager: MedicationManager = hass.data[DOMAIN]["managers"].pop(entry.entry_id)
    hass.data[DOMAIN].get("printers", {}).pop(entry.entry_id, None)
    await manager.async_close()
    if not hass.data[DOMAIN]["managers"]:
        frontend.async_remove_panel(hass, PANEL_URL)
        # Drop the card module too, otherwise reloading the entry after an
        # update would leave the previous version registered alongside the new
        # one and the older card class would win the element registration.
        frontend.remove_extra_js_url(hass, CARD_MODULE_URL)
        for service in SERVICES:
            hass.services.async_remove(DOMAIN, service)
        hass.data[DOMAIN]["api_registered"] = False
    return True


async def _async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Apply changed options."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ConfigEntry, device: DeviceEntry
) -> bool:
    """Allow removing devices whose medication no longer exists."""
    manager: MedicationManager | None = hass.data[DOMAIN]["managers"].get(
        entry.entry_id
    )
    if manager is None:
        return True
    known = {item["id"] for item in manager.data["medications"]} | {DOMAIN}
    return not any(
        domain == DOMAIN and identifier in known
        for domain, identifier in device.identifiers
    )


def _active_manager(hass: HomeAssistant) -> MedicationManager:
    managers = hass.data.get(DOMAIN, {}).get("managers", {})
    if not managers:
        raise HomeAssistantError("Medication Reminder is not configured")
    return next(iter(managers.values()))


def _register_services(hass: HomeAssistant) -> None:
    async def _guard(coroutine):
        try:
            return await coroutine
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err

    async def record(call: ServiceCall) -> None:
        await _guard(
            _active_manager(hass).async_record_intake(
                call.data["occurrence_id"],
                call.data.get("doses"),
                call.context.user_id,
            )
        )

    async def snooze(call: ServiceCall) -> None:
        await _guard(
            _active_manager(hass).async_snooze(
                call.data["occurrence_id"],
                dt_util.now() + timedelta(minutes=call.data["minutes"]),
            )
        )

    async def add_package(call: ServiceCall) -> None:
        await _guard(_active_manager(hass).async_save_package(dict(call.data)))

    async def record_unplanned(call: ServiceCall) -> None:
        await _guard(
            _active_manager(hass).async_record_unplanned_intake(
                call.data["items"],
                call.context.user_id,
                note=call.data.get("note", ""),
            )
        )

    async def schedule_intake(call: ServiceCall) -> ServiceResponse:
        occurrence = await _guard(
            _active_manager(hass).async_schedule_intake(
                call.data["items"],
                resolve_intake_time(call.data, dt_util.now()),
                title=call.data.get("title", ""),
                reason=call.data.get("reason", ""),
                reference=call.data.get("reference", ""),
                reminder={
                    "notify_services": call.data.get("notify_services", []),
                    "scripts": call.data.get("scripts", []),
                    "repeat_minutes": call.data["repeat_minutes"],
                    "reminder_window_minutes": call.data["reminder_window_minutes"],
                    "auto_miss_after_minutes": call.data["auto_miss_after_minutes"],
                },
            )
        )
        return {
            "occurrence_id": occurrence["id"],
            "scheduled_at": occurrence["scheduled_at"],
            "title": occurrence["regimen_name"],
        }

    async def cancel_intake(call: ServiceCall) -> ServiceResponse:
        return await _guard(
            _active_manager(hass).async_cancel_intake(
                call.data.get("occurrence_id", ""), call.data.get("reference", "")
            )
        )

    async def postpone_interval(call: ServiceCall) -> None:
        await _guard(
            _active_manager(hass).async_postpone_interval(call.data["occurrence_id"])
        )

    async def skip_intake(call: ServiceCall) -> None:
        await _guard(
            _active_manager(hass).async_skip(
                call.data["occurrence_id"], call.context.user_id
            )
        )

    async def delete_all_data(call: ServiceCall) -> None:
        await _guard(
            _active_manager(hass).async_delete_all_data(call.data["confirmation"])
        )

    occurrence_schema = vol.Schema({vol.Required("occurrence_id"): cv.string})

    hass.services.async_register(
        DOMAIN,
        "record_intake",
        record,
        schema=vol.Schema(
            {
                vol.Required("occurrence_id"): cv.string,
                vol.Optional("doses"): {cv.string: vol.Coerce(float)},
            }
        ),
    )
    # Changes master data or wipes it, so only an admin (or an automation) may.
    async_register_admin_service(
        hass,
        DOMAIN,
        "add_package",
        add_package,
        schema=vol.Schema(
            {
                vol.Required("medication_id"): cv.string,
                vol.Required("quantity"): vol.All(
                    vol.Coerce(float), vol.Range(min=0.001)
                ),
                vol.Optional("nickname", default=""): cv.string,
                vol.Optional("lot_number", default=""): cv.string,
                vol.Optional("expires_on", default=""): cv.string,
                vol.Optional("external_code", default=""): cv.string,
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        "record_unplanned_intake",
        record_unplanned,
        schema=vol.Schema(
            {
                vol.Required("items"): [
                    {
                        vol.Required("medication_id"): cv.string,
                        vol.Required("dose"): vol.All(
                            vol.Coerce(float), vol.Range(min=0.001)
                        ),
                    }
                ],
                vol.Optional("note", default=""): cv.string,
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        "schedule_intake",
        schedule_intake,
        schema=vol.Schema(
            {
                vol.Required("items"): vol.All(
                    cv.ensure_list,
                    vol.Length(min=1),
                    [
                        {
                            vol.Optional("medication_id"): cv.string,
                            vol.Optional("medication"): cv.string,
                            vol.Required("dose"): vol.All(
                                vol.Coerce(float), vol.Range(min=0.001)
                            ),
                        }
                    ],
                ),
                vol.Exclusive("scheduled_at", "intake_time"): cv.datetime,
                vol.Exclusive("time", "intake_time"): cv.time,
                vol.Exclusive("in_minutes", "intake_time"): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=525600)
                ),
                vol.Optional("date"): cv.date,
                vol.Optional("title", default=""): cv.string,
                vol.Optional("reason", default=""): cv.string,
                vol.Optional("reference", default=""): cv.string,
                vol.Optional("notify_services", default=list): vol.All(
                    cv.ensure_list, [cv.string]
                ),
                vol.Optional("scripts", default=list): vol.All(
                    cv.ensure_list, [cv.string]
                ),
                vol.Optional("repeat_minutes", default=30): vol.All(
                    vol.Coerce(int), vol.Range(min=5, max=1440)
                ),
                vol.Optional("reminder_window_minutes", default=180): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=10080)
                ),
                vol.Optional("auto_miss_after_minutes", default=0): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=43200)
                ),
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "cancel_intake",
        cancel_intake,
        schema=vol.Schema(
            {
                vol.Exclusive("occurrence_id", "intake_target"): cv.string,
                vol.Exclusive("reference", "intake_target"): cv.string,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, "postpone_interval", postpone_interval, schema=occurrence_schema
    )
    hass.services.async_register(
        DOMAIN, "skip_intake", skip_intake, schema=occurrence_schema
    )
    hass.services.async_register(
        DOMAIN,
        "snooze",
        snooze,
        schema=vol.Schema(
            {
                vol.Required("occurrence_id"): cv.string,
                vol.Required("minutes", default=30): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=10080)
                ),
            }
        ),
    )
    # Changes master data or wipes it, so only an admin (or an automation) may.
    async_register_admin_service(
        hass,
        DOMAIN,
        "delete_all_data",
        delete_all_data,
        schema=vol.Schema({vol.Required("confirmation"): cv.string}),
    )
