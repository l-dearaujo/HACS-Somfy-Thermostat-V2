"""API clients for Somfy Connected Thermostats.

Two transports are supported:

* ``SomfyCloudApi`` talks to the cloud REST API used by the official
  "Thermostat Connecté Somfy" mobile application (``th1.somfy.com``).
  This is the only transport that works with a standalone Wi-Fi thermostat
  (thermostat + its own Somfy Wi-Fi gateway, without a TaHoma box).

* ``SomfyLocalApi`` talks to the Overkiz local API exposed by TaHoma /
  Connexoon gateways (developer mode, HTTPS port 8443). Somfy does not expose
  every thermostat feature locally; this transport is a best effort for
  installations where the thermostat is paired with such a gateway.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import aiohttp

from .const import (
    CLOUD_API_URL,
    CLOUD_CLIENT_ID,
    CLOUD_CLIENT_SECRET,
    CLOUD_PHONE_TYPE,
    CLOUD_SMARTPHONE_NAME,
    CLOUD_TECHNICAL_ORIGIN_ID,
    CLOUD_TOKEN_URL,
    CLOUD_USER_AGENT,
    LOCAL_API_PATH,
    LOCAL_DEFAULT_PORT,
    LOCAL_TIMEOUT,
)

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)


class SomfyError(Exception):
    """Base error for the Somfy thermostat API."""


class SomfyAuthError(SomfyError):
    """Authentication failed (wrong credentials or expired token)."""


class SomfyConnectionError(SomfyError):
    """The remote service could not be reached."""


class SomfyAccessError(SomfyError):
    """The account is not allowed to access this resource."""


class SomfyNoDevicesError(SomfyError):
    """The account contains no compatible thermostat."""


@dataclass(slots=True)
class ThermostatDescriptor:
    """Static information about a thermostat."""

    thermostat_id: str
    name: str
    vendor_ids: list[str] = field(default_factory=list)
    sensor_id: str | None = None
    model: str | None = None


@dataclass(slots=True)
class ThermostatState:
    """Normalised thermostat state shared by both transports."""

    thermostat_id: str
    name: str
    current_temperature: float | None = None
    target_temperature: float | None = None
    humidity: float | None = None
    battery: float | None = None
    hvac_mode: str = "heat"
    preset_mode: str = "none"
    available: bool = True
    model: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _as_float(value: Any) -> float | None:
    """Return a float from an API value, or None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _clean_mode(value: Any) -> str:
    """Normalise a Somfy heating mode string."""
    if value is None:
        return ""
    return str(value).strip().lower().replace("-", "_").replace(" ", "_")


CLOUD_MODE_TO_PRESET = {
    "at_home": "home",
    "athome": "home",
    "home": "home",
    "away": "away",
    "sleep": "sleep",
    "sleeping": "sleep",
    "night": "sleep",
    "freeze": "freeze",
    "frost": "freeze",
    "frost_protection": "freeze",
    "geofencing": "geofencing",
    "manual": "none",
    "manuel": "none",
    "sudden_drop": "none",
}

PRESET_TO_LOCAL_MODE = {
    "home": "atHomeMode",
    "away": "awayMode",
    "sleep": "sleepingMode",
    "freeze": "freezeMode",
    "geofencing": "geofencingMode",
    "none": "manualMode",
}

LOCAL_MODE_TO_PRESET = {
    "athomemode": "home",
    "awaymode": "away",
    "sleepingmode": "sleep",
    "freezemode": "freeze",
    "geofencingmode": "geofencing",
    "manualmode": "none",
    "suddendropmode": "none",
}


def normalize_host(host: str) -> str:
    """Return a base HTTPS URL for a local gateway."""
    host = host.strip().rstrip("/")
    if not host:
        raise ValueError("Empty host")
    if "://" not in host:
        host = f"https://{host}"
    parsed = urlparse(host)
    netloc = parsed.netloc or parsed.path
    if netloc.count(":") == 0:
        netloc = f"{netloc}:{LOCAL_DEFAULT_PORT}"
    return f"https://{netloc}"


# ---------------------------------------------------------------------------
# Cloud transport (Somfy Thermostat mobile app API)
# ---------------------------------------------------------------------------


class SomfyCloudApi:
    """Client for the ``th1.somfy.com`` REST API."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        vendor_id: str | None = None,
    ) -> None:
        self._session = session
        self._username = username
        self._password = password
        # Stable identifier used by Somfy to recognise this "smartphone".
        # The official app uses Android's ANDROID_ID; any stable value works.
        self._vendor_id = vendor_id or uuid.uuid4().hex[:16]
        self._access_token: str | None = None
        self._refresh_token: str | None = None
        self._expires_at: float = 0
        self._descriptors: list[ThermostatDescriptor] = []
        self._info_cache: dict[str, dict[str, Any]] = {}
        self._vendor_cache: dict[str, str] = {}
        self._mode_settings: dict[str, dict[str, float]] = {}
        self._auth_lock = asyncio.Lock()
        self._registered = False

    @property
    def vendor_id(self) -> str:
        """Return the smartphone identifier used for this client."""
        return self._vendor_id

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": CLOUD_USER_AGENT,
            "Accept": "application/json",
            "technical_origin-id": CLOUD_TECHNICAL_ORIGIN_ID,
        }

    # -- Authentication -----------------------------------------------------

    async def async_login(self) -> None:
        """Authenticate with the user's Somfy account."""
        payload = {
            "client_id": CLOUD_CLIENT_ID,
            "client_secret": CLOUD_CLIENT_SECRET,
            "username": self._username,
            "password": self._password,
            "grant_type": "password",
        }
        await self._async_token_request(payload)

    async def _async_refresh(self) -> None:
        if not self._refresh_token:
            await self.async_login()
            return
        payload = {
            "client_id": CLOUD_CLIENT_ID,
            "client_secret": CLOUD_CLIENT_SECRET,
            "refresh_token": self._refresh_token,
            "grant_type": "refresh_token",
        }
        try:
            await self._async_token_request(payload)
        except SomfyAuthError:
            # The refresh token was revoked: fall back to a full login.
            await self.async_login()

    async def _async_token_request(self, payload: dict[str, Any]) -> None:
        token: Any = None
        try:
            # The official app sends the token request as form data; some older
            # clients used JSON. Try form encoding first and fall back to JSON
            # if the endpoint rejects the body format.
            for encoding in ("data", "json"):
                request_kwargs: dict[str, Any] = (
                    {"data": payload} if encoding == "data" else {"json": payload}
                )
                async with self._session.post(
                    CLOUD_TOKEN_URL,
                    headers=self._headers,
                    timeout=REQUEST_TIMEOUT,
                    **request_kwargs,
                ) as response:
                    if response.status in (400, 415) and encoding == "data":
                        continue
                    if response.status in (400, 401, 403):
                        raise SomfyAuthError(
                            f"Somfy rejected the credentials (HTTP {response.status})"
                        )
                    if response.status >= 400:
                        body = await response.text()
                        raise SomfyError(
                            "Token endpoint returned "
                            f"HTTP {response.status}: {body[:200]}"
                        )
                    token = await response.json(content_type=None)
                    break
        except aiohttp.ClientError as err:
            raise SomfyConnectionError(str(err)) from err
        except TimeoutError as err:
            raise SomfyConnectionError("Timeout while contacting Somfy") from err

        if not isinstance(token, dict) or not token.get("access_token"):
            raise SomfyAuthError("Somfy returned an invalid token response")

        self._access_token = token["access_token"]
        self._refresh_token = token.get("refresh_token") or self._refresh_token
        self._expires_at = time.time() + int(token.get("expires_in", 3600))

    async def _async_ensure_token(self) -> None:
        if self._access_token and time.time() < self._expires_at - 60:
            return
        async with self._auth_lock:
            if self._access_token and time.time() < self._expires_at - 60:
                return
            if self._refresh_token:
                await self._async_refresh()
            else:
                await self.async_login()

    # -- HTTP ---------------------------------------------------------------

    async def _async_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        _retry: bool = True,
        ok_statuses: frozenset[int] = frozenset(),
    ) -> Any:
        await self._async_ensure_token()
        headers = {
            **self._headers,
            "Authorization": f"Bearer {self._access_token}",
        }
        url = f"{CLOUD_API_URL}{path}"
        try:
            async with self._session.request(
                method,
                url,
                headers=headers,
                params=params,
                json=json,
                timeout=REQUEST_TIMEOUT,
            ) as response:
                if response.status == 401 and _retry:
                    async with self._auth_lock:
                        await self._async_refresh()
                    return await self._async_request(
                        method,
                        path,
                        params=params,
                        json=json,
                        _retry=False,
                        ok_statuses=ok_statuses,
                    )
                if response.status in ok_statuses:
                    return None
                if response.status == 403:
                    body = await response.text()
                    raise SomfyAccessError(
                        f"HTTP 403 on {path}: {body[:300]}"
                    )
                if response.status >= 400:
                    body = await response.text()
                    raise SomfyError(
                        f"HTTP {response.status} on {path}: {body[:300]}"
                    )
                if response.status == 204:
                    return None
                return await response.json(content_type=None)
        except aiohttp.ClientError as err:
            raise SomfyConnectionError(str(err)) from err
        except TimeoutError as err:
            raise SomfyConnectionError("Timeout while contacting Somfy") from err

    # -- Discovery ----------------------------------------------------------

    async def async_discover(self) -> list[ThermostatDescriptor]:
        """Return the thermostats of the account."""
        data = await self._async_request("GET", "/api/thermostats")
        results = data.get("results", []) if isinstance(data, dict) else data or []

        # The app registers the current phone before reading thermostat data.
        # Do the same so that ``all_informations`` is authorised for us.
        registered = await self._async_register_smartphone()

        descriptors: list[ThermostatDescriptor] = []
        for item in results:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            thermostat_id = str(item["id"])
            vendor_ids = [self._vendor_id]
            if registered:
                await self._async_associate_smartphone(thermostat_id)
            await self._async_load_mode_settings(thermostat_id)
            try:
                listed_vendor_ids = await self._async_get_smartphones(thermostat_id)
            except SomfyAuthError:
                raise
            except SomfyError as err:
                _LOGGER.debug(
                    "Could not list smartphones for thermostat %s: %s",
                    thermostat_id,
                    err,
                )
                listed_vendor_ids = []

            for vendor_id in listed_vendor_ids:
                if vendor_id not in vendor_ids:
                    vendor_ids.append(vendor_id)

            if not registered and len(vendor_ids) == 1:
                # No usable identifier: continue anyway so that the coordinator
                # reports a precise error instead of pretending there is no
                # thermostat.
                _LOGGER.warning(
                    "No smartphone identifier could be registered for thermostat %s",
                    thermostat_id,
                )

            descriptors.append(
                ThermostatDescriptor(
                    thermostat_id=thermostat_id,
                    name=str(item.get("name") or "Somfy Thermostat"),
                    vendor_ids=vendor_ids,
                    model=str(item.get("type", {}).get("typeLabel") or "") or None,
                )
            )

        if not descriptors:
            raise SomfyNoDevicesError("No thermostat found on this Somfy account")

        self._descriptors = descriptors
        return descriptors

    async def _async_register_smartphone(self) -> bool:
        """Register Home Assistant as a smartphone of the account.

        Returns True when the vendor id is (or was already) registered.
        """
        if self._registered:
            return True

        payload: dict[str, Any] = {
            "name": CLOUD_SMARTPHONE_NAME,
            "vendor_id": self._vendor_id,
            "phone_type": CLOUD_PHONE_TYPE,
        }
        # The app always sends a Firebase push token. Home Assistant has none,
        # so try without it first and fall back to a harmless placeholder.
        attempts = (payload, {**payload, "push_token": f"ha-{self._vendor_id}"})
        last_error: SomfyError | None = None
        for index, body in enumerate(attempts):
            try:
                await self._async_request(
                    "POST",
                    "/api/smartphones",
                    json=body,
                    ok_statuses=frozenset({409}),
                )
            except SomfyAuthError:
                raise
            except SomfyError as err:
                last_error = err
                if index + 1 < len(attempts):
                    _LOGGER.debug(
                        "Smartphone registration attempt failed (%s), retrying", err
                    )
                continue
            self._registered = True
            _LOGGER.debug(
                "Registered Home Assistant with Somfy as smartphone %s",
                self._vendor_id,
            )
            return True

        _LOGGER.warning(
            "Could not register Home Assistant as a Somfy smartphone: %s",
            last_error,
        )
        return False

    async def _async_associate_smartphone(self, thermostat_id: str) -> bool:
        """Associate this client's smartphone with a thermostat.

        Registering a smartphone (``POST /smartphones``) only creates it on the
        account; the thermostat API also requires an explicit association via
        ``POST /thermostats/{id}/smartphones`` before ``all_informations`` is
        allowed.
        """
        body = {
            "name": CLOUD_SMARTPHONE_NAME,
            "vendor_id": self._vendor_id,
        }
        try:
            await self._async_request(
                "POST",
                f"/api/thermostats/{thermostat_id}/smartphones",
                json=body,
                ok_statuses=frozenset({409}),
            )
        except SomfyAuthError:
            raise
        except SomfyError as err:
            _LOGGER.debug(
                "Could not associate smartphone %s with thermostat %s: %s",
                self._vendor_id,
                thermostat_id,
                err,
            )
            return False

        _LOGGER.debug(
            "Associated smartphone %s with thermostat %s",
            self._vendor_id,
            thermostat_id,
        )
        return True

    async def _async_load_mode_settings(self, thermostat_id: str) -> None:
        """Cache the target temperature configured for each heating mode.

        ``heating_modes`` is not available on every account (some legacy
        thermostats answer ``403``), so failures are ignored: the current
        target temperature is used as a fallback when sending a command.
        """
        try:
            data = await self._async_request(
                "GET", f"/api/thermostats/{thermostat_id}/heating_modes"
            )
        except SomfyAuthError:
            raise
        except SomfyError as err:
            _LOGGER.debug(
                "Could not read heating modes for thermostat %s: %s",
                thermostat_id,
                err,
            )
            return

        if not isinstance(data, dict):
            return

        settings: dict[str, float] = {}
        for key, value in data.items():
            temperature = _as_float(value)
            if temperature is not None:
                settings[_clean_mode(key)] = temperature
        if settings:
            self._mode_settings[thermostat_id] = settings
            _LOGGER.debug(
                "Heating mode temperatures for thermostat %s: %s",
                thermostat_id,
                settings,
            )

    async def _async_get_smartphones(self, thermostat_id: str) -> list[str]:
        """Return candidate smartphone identifiers for a thermostat.

        The ``vendor_id`` is the identifier used by historical clients. Some
        accounts also expose a numeric ``id``; both are kept as candidates
        because Somfy may deny access to a stale phone registration.
        """
        data = await self._async_request(
            "GET", f"/api/thermostats/{thermostat_id}/smartphones"
        )
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            items = data.get("results", [])
        else:
            items = []

        candidates: list[str] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            for key in ("vendor_id", "id"):
                value = item.get(key)
                if value is None or value == "":
                    continue
                candidate = str(value)
                if candidate not in candidates:
                    candidates.append(candidate)
            _LOGGER.debug(
                "Thermostat %s smartphone %r: vendor_id=%s id=%s",
                thermostat_id,
                item.get("name"),
                item.get("vendor_id"),
                item.get("id"),
            )

        if not candidates:
            raise SomfyError("No registered smartphone for this thermostat")
        return candidates

    async def _async_get_info(self, descriptor: ThermostatDescriptor) -> dict[str, Any]:
        candidates: list[str] = []
        cached = self._vendor_cache.get(descriptor.thermostat_id)
        if cached:
            candidates.append(cached)
        candidates.extend(
            vendor_id
            for vendor_id in descriptor.vendor_ids
            if vendor_id not in candidates
        )
        if not candidates:
            raise SomfyError(
                f"No smartphone identifier available for {descriptor.name}"
            )

        partial = descriptor.thermostat_id in self._info_cache
        last_error: SomfyError | None = None
        for vendor_id in candidates:
            try:
                data = await self._async_request(
                    "GET",
                    (
                        f"/api/smartphones/{vendor_id}"
                        f"/thermostats/{descriptor.thermostat_id}/all_informations"
                    ),
                    params={"timestamp": 1 if partial else 0},
                )
                if not isinstance(data, dict):
                    raise SomfyError("Unexpected thermostat payload")
            except (SomfyAuthError, SomfyConnectionError):
                raise
            except SomfyError as err:
                last_error = err
                _LOGGER.debug(
                    "Cannot read thermostat %s with smartphone identifier %s: %s",
                    descriptor.thermostat_id,
                    vendor_id,
                    err,
                )
                continue

            # Remember the identifier that works for this thermostat.
            self._vendor_cache[descriptor.thermostat_id] = vendor_id

            if partial:
                merged = {**self._info_cache[descriptor.thermostat_id], **data}
            else:
                merged = data
            self._info_cache[descriptor.thermostat_id] = merged
            return merged

        raise SomfyError(
            f"Somfy denied access to thermostat {descriptor.name} "
            f"({descriptor.thermostat_id}) for every known smartphone "
            "identifier. Open the thermostat once in the official Somfy app, "
            "then reload the integration. If it still fails, run "
            "tools/probe_cloud.py to inspect the account's smartphone "
            "registrations."
        ) from last_error

    # -- Polling ------------------------------------------------------------

    async def async_update(self) -> dict[str, ThermostatState]:
        """Fetch the state of every thermostat."""
        if not self._descriptors:
            await self.async_discover()

        states: dict[str, ThermostatState] = {}
        for descriptor in self._descriptors:
            info = await self._async_get_info(descriptor)
            states[descriptor.thermostat_id] = self._build_state(descriptor, info)
        return states

    def _build_state(
        self, descriptor: ThermostatDescriptor, info: dict[str, Any]
    ) -> ThermostatState:
        mode = _clean_mode(info.get("mode"))
        derogation = info.get("latest_derogation")
        target = _as_float(info.get("temperature_consigne"))

        if isinstance(derogation, dict):
            derogation_temperature = _as_float(derogation.get("temperature"))
            if derogation_temperature is not None and derogation_temperature > 0:
                target = derogation_temperature
            if mode in ("", "manual", "manuel"):
                mode = _clean_mode(derogation.get("heating_mode")) or mode

        if target is None:
            payload_mode_settings = info.get("mode_settings")
            if isinstance(payload_mode_settings, dict):
                target = _as_float(payload_mode_settings.get(mode))

        mode_settings = self._mode_settings.get(descriptor.thermostat_id)
        if target is None and isinstance(mode_settings, dict):
            target = _as_float(mode_settings.get(mode))

        preset = CLOUD_MODE_TO_PRESET.get(mode, "none")
        hvac = "off" if mode in ("freeze", "frost", "frost_protection") else "heat"

        activation = _clean_mode(info.get("activation_status"))
        if activation in ("off", "inactive", "disabled", "stopped"):
            hvac = "off"

        attributes: dict[str, Any] = {}
        if info.get("regulation"):
            attributes["regulation"] = info["regulation"]
        if mode:
            attributes["somfy_mode"] = mode
        if isinstance(derogation, dict) and derogation.get("finish_at"):
            attributes["derogation_end"] = derogation["finish_at"]
        if isinstance(mode_settings, dict) and mode_settings:
            attributes["mode_temperatures"] = dict(mode_settings)
        schedule = info.get("schedules")
        if isinstance(schedule, list) and schedule:
            name = schedule[0].get("program_name") if isinstance(schedule[0], dict) else None
            if name:
                attributes["schedule"] = name

        return ThermostatState(
            thermostat_id=descriptor.thermostat_id,
            name=descriptor.name,
            current_temperature=_as_float(info.get("temperature")),
            target_temperature=target,
            humidity=_as_float(info.get("humidity")),
            battery=_as_float(info.get("battery")),
            hvac_mode=hvac,
            preset_mode=preset,
            available=True,
            model=descriptor.model,
            attributes=attributes,
        )

    # -- Commands -----------------------------------------------------------

    async def async_set_temperature(
        self, thermostat_id: str, temperature: float
    ) -> None:
        await self._async_send_command(
            thermostat_id,
            self._derogation_payload(thermostat_id, "manuel", temperature),
        )

    async def async_set_preset_mode(
        self,
        thermostat_id: str,
        preset: str,
        target_temperature: float | None = None,
    ) -> None:
        if preset == "none":
            mode = "manuel"
            temperature = target_temperature
        else:
            mode = {
                "home": "at_home",
                "away": "away",
                "sleep": "sleep",
                "freeze": "freeze",
                "geofencing": "geofencing",
            }.get(preset, "manuel")
            temperature = self._mode_temperature(
                thermostat_id, mode, target_temperature
            )
        await self._async_send_command(
            thermostat_id,
            self._derogation_payload(thermostat_id, mode, temperature),
        )

    async def async_set_hvac_mode(
        self,
        thermostat_id: str,
        hvac_mode: str,
        target_temperature: float | None = None,
    ) -> None:
        if hvac_mode == "off":
            await self.async_set_preset_mode(thermostat_id, "freeze")
        else:
            await self.async_set_preset_mode(thermostat_id, "none", target_temperature)

    def _mode_temperature(
        self, thermostat_id: str, mode: str, fallback: float | None
    ) -> float:
        """Return the configured temperature for a heating mode."""
        temperature = self._mode_settings.get(thermostat_id, {}).get(mode)
        if temperature is None:
            temperature = fallback
        if temperature is None:
            temperature = self._mode_settings.get(thermostat_id, {}).get("manuel")
        if temperature is None:
            temperature = 19.0
        return float(temperature)

    def _derogation_payload(
        self, thermostat_id: str, mode: str, temperature: float | None
    ) -> dict[str, Any]:
        """Build the payload of the app's ``target_temperature`` request.

        The official app always sends numbers (its model uses primitive
        ``long``/``float`` fields), so ``None`` values must be avoided: the API
        would otherwise receive ``null`` where it expects a number.
        """
        temperature = self._mode_temperature(thermostat_id, mode, temperature)
        return {
            "heating_mode": mode,
            "derogation_type": "further_notice",
            "duration": -1,
            "started_at": int(time.time()),
            "finish_at": -1,
            "target_temperature": temperature,
        }

    async def _async_send_command(
        self, thermostat_id: str, payload: dict[str, Any]
    ) -> None:
        await self._async_request(
            "PATCH",
            f"/api/thermostats/{thermostat_id}/target_temperature",
            json=payload,
        )
        # The next poll must return a full payload, because a command can change
        # fields that are not part of the incremental update.
        self._info_cache.pop(thermostat_id, None)


# ---------------------------------------------------------------------------
# Local transport (Overkiz / TaHoma developer mode)
# ---------------------------------------------------------------------------


def _state_values(device: dict[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for state in device.get("states", []):
        if isinstance(state, dict) and state.get("name"):
            values[str(state["name"])] = state.get("value")
    return values


def _is_temperature_sensor(device: dict[str, Any]) -> bool:
    controllable = str(device.get("controllableName") or "").lower()
    if "temperaturesensor" in controllable:
        return True
    return "core:TemperatureState" in _state_values(device)


def _is_thermostat_device(device: dict[str, Any]) -> bool:
    controllable = str(device.get("controllableName") or "").lower()
    definition = device.get("definition") or {}
    ui_class = str(definition.get("uiClass") or "").lower()
    label = str(device.get("label") or "").lower()

    if "temperaturesensor" in controllable or ui_class == "temperaturesensor":
        return False
    return (
        "thermostat" in controllable
        or ui_class in ("heatingsystem", "thermostat")
        or "thermostat" in label
    )


class SomfyLocalApi:
    """Client for the Overkiz local API (TaHoma / Connexoon)."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        token: str,
    ) -> None:
        self._session = session
        self._host = normalize_host(host)
        self._token = token
        self._descriptors: list[ThermostatDescriptor] = []
        self._devices: dict[str, dict[str, Any]] = {}

    @property
    def _base_url(self) -> str:
        return f"{self._host}{LOCAL_API_PATH}"

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
        }

    async def _async_get_setup(self) -> dict[str, Any]:
        try:
            async with self._session.get(
                f"{self._base_url}/setup",
                headers=self._headers,
                timeout=aiohttp.ClientTimeout(total=LOCAL_TIMEOUT),
            ) as response:
                if response.status in (401, 403):
                    raise SomfyAuthError("Invalid or expired local API token")
                if response.status >= 400:
                    body = await response.text()
                    raise SomfyError(
                        f"Local API returned HTTP {response.status}: {body[:200]}"
                    )
                setup = await response.json(content_type=None)
        except aiohttp.ClientError as err:
            raise SomfyConnectionError(str(err)) from err
        except TimeoutError as err:
            raise SomfyConnectionError("Timeout while contacting the gateway") from err

        if not isinstance(setup, dict) or "devices" not in setup:
            raise SomfyError("Unexpected local API response")
        return setup

    async def async_discover(self) -> list[ThermostatDescriptor]:
        setup = await self._async_get_setup()
        devices = setup.get("devices", [])
        descriptors: list[ThermostatDescriptor] = []

        for device in devices:
            if not _is_thermostat_device(device):
                continue
            device_url = str(device.get("deviceURL") or "")
            if not device_url:
                continue
            descriptors.append(
                ThermostatDescriptor(
                    thermostat_id=device_url,
                    name=str(device.get("label") or "Somfy Thermostat"),
                    model=str(
                        (device.get("definition") or {}).get("uiClass")
                        or device.get("controllableName")
                        or ""
                    )
                    or None,
                )
            )

        if not descriptors:
            raise SomfyNoDevicesError(
                "No thermostat exposed by this gateway. The local Overkiz API "
                "does not expose every Somfy thermostat."
            )

        self._descriptors = descriptors
        return descriptors

    def _resolve_sensor(
        self, device_url: str, devices: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        thermostat = next(
            (d for d in devices if d.get("deviceURL") == device_url), None
        )
        if thermostat is None:
            return None

        same_subsystem = thermostat.get("subsystemId")
        candidates = [
            device
            for device in devices
            if device.get("deviceURL") != device_url and _is_temperature_sensor(device)
        ]
        for candidate in candidates:
            if (
                same_subsystem is not None
                and candidate.get("subsystemId") == same_subsystem
            ):
                return candidate
        return candidates[0] if candidates else None

    async def async_update(self) -> dict[str, ThermostatState]:
        if not self._descriptors:
            await self.async_discover()

        setup = await self._async_get_setup()
        devices: list[dict[str, Any]] = setup.get("devices", [])
        self._devices = {str(d.get("deviceURL")): d for d in devices}

        states: dict[str, ThermostatState] = {}
        for descriptor in self._descriptors:
            device = self._devices.get(descriptor.thermostat_id)
            if device is None:
                states[descriptor.thermostat_id] = ThermostatState(
                    thermostat_id=descriptor.thermostat_id,
                    name=descriptor.name,
                    available=False,
                    model=descriptor.model,
                )
                continue
            sensor = self._resolve_sensor(descriptor.thermostat_id, devices)
            states[descriptor.thermostat_id] = self._build_state(
                descriptor, device, sensor
            )
        return states

    def _build_state(
        self,
        descriptor: ThermostatDescriptor,
        device: dict[str, Any],
        sensor: dict[str, Any] | None,
    ) -> ThermostatState:
        values = _state_values(device)
        if sensor is not None:
            sensor_values = _state_values(sensor)
            for key, value in sensor_values.items():
                values.setdefault(key, value)

        current = (
            _as_float(values.get("somfythermostat:TemperatureState"))
            or _as_float(values.get("core:TemperatureState"))
            or _as_float(values.get("core:AmbientTemperatureState"))
        )
        humidity = _as_float(
            values.get("somfythermostat:RelativeHumidityState")
        ) or _as_float(values.get("core:RelativeHumidityState"))
        battery = _as_float(
            values.get("somfythermostat:BatteryLevelState")
        ) or _as_float(values.get("core:BatteryLevelState"))

        activation = _clean_mode(values.get("core:DerogationActivationState"))
        derogation_active = activation in ("active", "on", "true", "1")

        if derogation_active:
            mode_raw = values.get("somfythermostat:DerogationHeatingModeState")
        else:
            mode_raw = values.get("somfythermostat:HeatingModeState")
        mode_key = _clean_mode(mode_raw).replace("_", "")
        preset = LOCAL_MODE_TO_PRESET.get(mode_key, "none")

        if derogation_active:
            target = _as_float(
                values.get("somfythermostat:DerogatedTargetTemperatureState")
            ) or _as_float(values.get("core:DerogatedTargetTemperatureState"))
        else:
            target = _as_float(
                values.get("somfythermostat:TargetTemperatureState")
            ) or _as_float(values.get("core:TargetTemperatureState"))

        if target is None:
            target = _as_float(values.get(_preset_target_state(preset)))

        off = _clean_mode(values.get("core:OnOffState")) in ("off", "false", "0")
        off = off or _clean_mode(values.get("core:HeatingOnOffState")) in (
            "off",
            "false",
            "0",
        )
        hvac = "off" if off or preset == "freeze" else "heat"

        attributes: dict[str, Any] = {}
        if mode_raw:
            attributes["somfy_mode"] = str(mode_raw)
        if values.get("somfythermostat:StatusState"):
            attributes["status"] = values["somfythermostat:StatusState"]

        available = bool(device.get("available", True)) and bool(
            device.get("enabled", True)
        )

        return ThermostatState(
            thermostat_id=descriptor.thermostat_id,
            name=str(device.get("label") or descriptor.name),
            current_temperature=current,
            target_temperature=target,
            humidity=humidity,
            battery=battery,
            hvac_mode=hvac,
            preset_mode=preset,
            available=available,
            model=str(
                (device.get("definition") or {}).get("uiClass") or descriptor.model
            ),
            attributes=attributes,
        )

    # -- Commands -----------------------------------------------------------

    async def _async_execute(
        self, device_url: str, commands: list[dict[str, Any]]
    ) -> None:
        payload = {
            "label": "Home Assistant",
            "actions": [{"deviceURL": device_url, "commands": commands}],
        }
        try:
            async with self._session.post(
                f"{self._base_url}/exec/apply",
                headers=self._headers,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=LOCAL_TIMEOUT),
            ) as response:
                if response.status in (401, 403):
                    raise SomfyAuthError("Invalid or expired local API token")
                if response.status >= 400:
                    body = await response.text()
                    raise SomfyError(
                        f"Command failed with HTTP {response.status}: {body[:200]}"
                    )
        except aiohttp.ClientError as err:
            raise SomfyConnectionError(str(err)) from err
        except TimeoutError as err:
            raise SomfyConnectionError("Timeout while sending the command") from err

    async def async_set_temperature(
        self, thermostat_id: str, temperature: float
    ) -> None:
        value = float(temperature)
        await self._async_execute(
            thermostat_id,
            [
                {"name": "setDerogation", "parameters": [value, "further_notice"]},
                {"name": "setModeTemperature", "parameters": ["manualMode", value]},
                {"name": "refreshState", "parameters": []},
            ],
        )

    async def async_set_preset_mode(
        self,
        thermostat_id: str,
        preset: str,
        target_temperature: float | None = None,
    ) -> None:
        mode = PRESET_TO_LOCAL_MODE.get(preset, "manualMode")
        commands: list[dict[str, Any]] = []
        if preset == "none":
            if target_temperature is not None:
                commands.extend(
                    [
                        {
                            "name": "setDerogation",
                            "parameters": [
                                float(target_temperature),
                                "further_notice",
                            ],
                        },
                        {
                            "name": "setModeTemperature",
                            "parameters": ["manualMode", float(target_temperature)],
                        },
                    ]
                )
            else:
                # No setpoint available: return to the programmed schedule.
                commands.append({"name": "exitDerogation", "parameters": []})
        else:
            commands.append(
                {"name": "setDerogation", "parameters": [mode, "further_notice"]}
            )
        commands.append({"name": "refreshState", "parameters": []})
        await self._async_execute(thermostat_id, commands)

    async def async_set_hvac_mode(
        self,
        thermostat_id: str,
        hvac_mode: str,
        target_temperature: float | None = None,
    ) -> None:
        if hvac_mode == "off":
            await self.async_set_preset_mode(thermostat_id, "freeze")
        else:
            await self.async_set_preset_mode(
                thermostat_id, "none", target_temperature
            )

    async def async_close(self) -> None:
        """Nothing to close: the session is owned by Home Assistant."""


def _preset_target_state(preset: str) -> str:
    return {
        "home": "somfythermostat:AtHomeTargetTemperatureState",
        "away": "somfythermostat:AwayModeTargetTemperatureState",
        "sleep": "somfythermostat:SleepingModeTargetTemperatureState",
        "freeze": "somfythermostat:FreezeModeTargetTemperatureState",
        "geofencing": "somfythermostat:GeofencingModeTargetTemperatureState",
    }.get(preset, "somfythermostat:ManualModeTargetTemperatureState")
