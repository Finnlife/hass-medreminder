"""HTTP API for other applications, such as a phone app's backend.

Every answer is JSON. A refused request carries a stable ``error`` code next to
the readable message, because the answer decides what a client tells its user:
"not enough stock" must never look like "Home Assistant is down".
"""

from __future__ import annotations

from asyncio import shield
from collections.abc import Callable, Coroutine
from datetime import timedelta
from http import HTTPStatus
from typing import Any

import voluptuous as vol
from aiohttp import web
from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from .client_data import intake_view, list_intakes, list_medications, scan
from .const import DOMAIN
from .errors import RequestError
from .manager import MedicationManager
from .models import REQUEST_ID_PATTERN

API_VERSION = 1
BASE_URL = f"/api/{DOMAIN}/v{API_VERSION}"
# Longer than any code printed on a box; keeps a request from being used to
# make the parser chew on megabytes.
MAX_CODE_LENGTH = 512

STATUS_BY_CODE = {
    "ambiguous_code": HTTPStatus.CONFLICT,
    "intake_closed": HTTPStatus.CONFLICT,
    "invalid_dose": HTTPStatus.CONFLICT,
    "not_enough_stock": HTTPStatus.CONFLICT,
    "request_id_conflict": HTTPStatus.CONFLICT,
    "not_ready": HTTPStatus.SERVICE_UNAVAILABLE,
    "unknown_code": HTTPStatus.NOT_FOUND,
    "unknown_intake": HTTPStatus.NOT_FOUND,
    "unknown_medication": HTTPStatus.NOT_FOUND,
}


def _number(value: Any) -> int | float:
    """Accept JSON numbers only; true would otherwise count as a dose of 1."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise vol.Invalid("expected a number")
    return value


_DOSE = vol.All(_number, vol.Coerce(float), vol.Range(min=0.001))
_REQUEST_ID = vol.All(str, vol.Match(REQUEST_ID_PATTERN))

SCAN_SCHEMA = vol.Schema(
    {vol.Required("code"): vol.All(str, vol.Length(min=1, max=MAX_CODE_LENGTH))}
)
RECORD_SCHEMA = vol.Schema(
    {
        vol.Required("request_id"): _REQUEST_ID,
        vol.Optional("doses"): vol.All({str: _DOSE}, vol.Length(min=1)),
    }
)
UNPLANNED_SCHEMA = vol.Schema(
    {
        vol.Required("request_id"): _REQUEST_ID,
        vol.Required("items"): vol.All(
            [{vol.Required("medication_id"): str, vol.Required("dose"): _DOSE}],
            vol.Length(min=1, max=50),
        ),
        vol.Optional("taken_at"): str,
        vol.Optional("note", default=""): vol.All(str, vol.Length(max=500)),
    }
)
SNOOZE_SCHEMA = vol.Schema(
    {vol.Required("minutes"): vol.All(_number, int, vol.Range(min=1, max=10080))}
)
EMPTY_SCHEMA = vol.Schema({})


@callback
def async_register_http_api(hass: HomeAssistant) -> None:
    """Register the views. They stay for good; a view cannot be removed again."""
    for view in (
        InfoView,
        ScanView,
        IntakesView,
        MedicationsView,
        RecordIntakeView,
        SkipIntakeView,
        SnoozeIntakeView,
    ):
        hass.http.register_view(view)


class _ApiView(HomeAssistantView):
    """Shared handling of the manager, the request body and refused requests."""

    async def _answer(
        self,
        request: web.Request,
        operation: Callable[[MedicationManager, dict[str, Any]], Coroutine[Any, Any, Any]],
        schema: vol.Schema | None = None,
    ) -> web.Response:
        try:
            hass = request.app[KEY_HASS]
            managers = hass.data.get(DOMAIN, {}).get("managers", {})
            manager = next(iter(managers.values()), None)
            if manager is None:
                raise RequestError("not_ready", "Medication Reminder is not set up")
            body = await _body(request, schema) if schema else {}
            # A client that gives up closes the connection, which cancels this
            # handler. An intake must not stop halfway through being recorded.
            return self.json(
                await shield(
                    hass.async_create_task(
                        operation(manager, body), f"{DOMAIN} api {request.path}"
                    )
                )
            )
        except RequestError as err:
            code, message = err.code, str(err)
        except (ValueError, TypeError, KeyError) as err:
            code, message = "invalid_request", str(err)
        return self.json(
            {"error": code, "message": message},
            STATUS_BY_CODE.get(code, HTTPStatus.BAD_REQUEST),
        )


async def _body(request: web.Request, schema: vol.Schema) -> dict[str, Any]:
    try:
        raw = await request.json() if request.can_read_body else {}
    except ValueError as err:
        raise ValueError("Body must be valid JSON") from err
    try:
        return schema(raw)
    except vol.Invalid as err:
        raise ValueError(f"Invalid body: {err}") from err


class InfoView(_ApiView):
    """Tell a client that the address, the token and the integration work."""

    url = BASE_URL
    name = f"api:{DOMAIN}"

    async def get(self, request: web.Request) -> web.Response:
        """Return the API version."""

        async def operation(_manager, _body):
            return {
                "api_version": API_VERSION,
                "server_time": dt_util.now().isoformat(),
            }

        return await self._answer(request, operation)


class ScanView(_ApiView):
    """Say what a scanned code is, without recording anything."""

    url = f"{BASE_URL}/scan"
    name = f"api:{DOMAIN}:scan"

    async def post(self, request: web.Request) -> web.Response:
        """Resolve a code from a printed label or a medication box."""

        async def operation(manager, body):
            return scan(manager, body["code"])

        return await self._answer(request, operation, SCAN_SCHEMA)


class MedicationsView(_ApiView):
    """List the medications an unplanned intake can be recorded for."""

    url = f"{BASE_URL}/medications"
    name = f"api:{DOMAIN}:medications"

    async def get(self, request: web.Request) -> web.Response:
        """Return all medications with their open packages."""

        async def operation(manager, _body):
            return list_medications(manager)

        return await self._answer(request, operation)


class IntakesView(_ApiView):
    """List intakes and record unplanned ones."""

    url = f"{BASE_URL}/intakes"
    name = f"api:{DOMAIN}:intakes"

    async def get(self, request: web.Request) -> web.Response:
        """Return the open intakes, those closed today and the upcoming ones."""

        async def operation(manager, _body):
            return list_intakes(manager)

        return await self._answer(request, operation)

    async def post(self, request: web.Request) -> web.Response:
        """Record an intake that was not planned."""

        async def operation(manager, body):
            taken_at = None
            if "taken_at" in body:
                taken_at = dt_util.parse_datetime(body["taken_at"])
                if taken_at is None or taken_at.tzinfo is None:
                    raise ValueError("taken_at must be a time with an offset")
            intake = await manager.async_record_unplanned_intake(
                body["items"],
                self.context(request).user_id,
                taken_at,
                body["note"],
                request_id=body["request_id"],
            )
            return {"intake": intake_view(manager, intake)}

        return await self._answer(request, operation, UNPLANNED_SCHEMA)


class RecordIntakeView(_ApiView):
    """Record a planned intake, completely or in part."""

    url = f"{BASE_URL}/intakes/{{intake_id}}/record"
    name = f"api:{DOMAIN}:intakes:record"

    async def post(self, request: web.Request, intake_id: str) -> web.Response:
        """Record the given doses, or everything that is still open."""

        async def operation(manager, body):
            intake = await manager.async_record_intake(
                intake_id,
                body.get("doses"),
                self.context(request).user_id,
                request_id=body["request_id"],
            )
            return {"intake": intake_view(manager, intake)}

        return await self._answer(request, operation, RECORD_SCHEMA)


class SkipIntakeView(_ApiView):
    """Skip an intake."""

    url = f"{BASE_URL}/intakes/{{intake_id}}/skip"
    name = f"api:{DOMAIN}:intakes:skip"

    async def post(self, request: web.Request, intake_id: str) -> web.Response:
        """Close the intake without taking anything from the stock."""

        async def operation(manager, _body):
            intake = await manager.async_skip(
                intake_id, self.context(request).user_id
            )
            if intake["status"] != "skipped":
                raise RequestError("intake_closed", "Intake is already closed")
            return {"intake": intake_view(manager, intake)}

        return await self._answer(request, operation, EMPTY_SCHEMA)


class SnoozeIntakeView(_ApiView):
    """Remind later."""

    url = f"{BASE_URL}/intakes/{{intake_id}}/snooze"
    name = f"api:{DOMAIN}:intakes:snooze"

    async def post(self, request: web.Request, intake_id: str) -> web.Response:
        """Snooze the intake for some minutes, counted from now."""

        async def operation(manager, body):
            intake = await manager.async_snooze(
                intake_id, dt_util.now() + timedelta(minutes=body["minutes"])
            )
            return {"intake": intake_view(manager, intake)}

        return await self._answer(request, operation, SNOOZE_SCHEMA)
