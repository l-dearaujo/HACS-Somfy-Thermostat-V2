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
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import aiohttp

from .const import (
    CLOUD_API_URL,
    CLOUD_CLIENT_ID,
    CLOUD_CLIENT_SECRET,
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


class SomfyNoDevicesError(SomfyError):
    """The account contains no compatible thermostat."""


@dataclass(slots=True)
class ThermostatDescriptor:
    """Static information about a thermostat."""

    thermostat_id: str
    name: str
    vendor_id: str | None = None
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
    ) -> None:
        self._session = session
        self._username = username
        self._password = password
        self._access_token: str | None = None
        self._refresh_token: str | None = None
        self._expires_at: float = 0
        self._descriptors: list[ThermostatDescriptor] = []
        self._info_cache: dict[str, dict[str, Any]] = {}
        self._auth_lock = asyncio.Lock()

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
            # The Somfy token endpoint is used as JSON by the current mobile
            # app and as form data by older clients. Try JSON first and fall
            # back to form encoding if the endpoint rejects the body format.
            for encoding in ("json", "data"):
                request_kwargs: dict[str, Any] = (
                    {"json": payload} if encoding == "json" else {"data": payload}
                )
                async with self._session.post(
                    CLOUD_TOKEN_URL, timeout=REQUEST_TIMEOUT, **request_kwargs
                ) as response:
                    if response.status in (400, 415) and encoding == "json":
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
    ) -> Any:
        await self._async_ensure_token()
        headers = {
            "Authorization": f"Bearer {self._access_token}",
            "User-Agent": CLOUD_USER_AGENT,
            "Accept": "application/json",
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
                        method, path, params=params, json=json, _retry=False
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

        descriptors: list[ThermostatDescriptor] = []
        for item in results:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            thermostat_id = str(item["id"])
            vendor_id: str | None = None
            try:
                smartphone = await self._async_get_smartphone(thermostat_id)
            except SomfyAuthError:
                raise
            except SomfyError as err:
                # The API needs a registered smartphone to read the thermostat
                # state, so a thermostat without one cannot be controlled.
                _LOGGER.warning(
                    "Skipping thermostat %s: no smartphone identifier (%s)",
                    thermostat_id,
                    err,
                )
                continue
            else:
                vendor_id = smartphone

            descriptors.append(
                ThermostatDescriptor(
                    thermostat_id=thermostat_id,
                    name=str(item.get("name") or "Somfy Thermostat"),
                    vendor_id=vendor_id,
                    model=str(item.get("type", {}).get("typeLabel") or "") or None,
                )
            )

        if not descriptors:
            raise SomfyNoDevicesError("No thermostat found on this Somfy account")

        self._descriptors = descriptors
        return descriptors

    async def _async_get_smartphone(self, thermostat_id: str) -> str:
        data = await self._async_request(
            "GET", f"/api/thermostats/{thermostat_id}/smartphones"
        )
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            items = data.get("results", [])
        else:
            items = []
        for item in items:
            if isinstance(item, dict) and item.get("vendor_id"):
                return str(item["vendor_id"])
        raise SomfyError("No registered smartphone for this thermostat")

    async def _async_get_info(self, descriptor: ThermostatDescriptor) -> dict[str, Any]:
        if not descriptor.vendor_id:
            raise SomfyError(
                f"No smartphone identifier available for {descriptor.name}"
            )

        partial = descriptor.thermostat_id in self._info_cache
        data = await self._async_request(
            "GET",
            (
                f"/api/smartphones/{descriptor.vendor_id}"
                f"/thermostats/{descriptor.thermostat_id}/all_informations"
            ),
            params={"timestamp": 1 if partial else 0},
        )
        if not isinstance(data, dict):
            raise SomfyError("Unexpected thermostat payload")

        if partial:
            merged = {**self._info_cache[descriptor.thermostat_id], **data}
        else:
            merged = data
        self._info_cache[descriptor.thermostat_id] = merged
        return merged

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
            mode_settings = info.get("mode_settings")
            if isinstance(mode_settings, dict):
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
            {
                "heating_mode": "manuel",
                "derogation_type": "next_mode",
                "duration": None,
                "started_at": None,
                "finish_at": None,
                "target_temperature": float(temperature),
            },
        )

    async def async_set_preset_mode(
        self,
        thermostat_id: str,
        preset: str,
        target_temperature: float | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "derogation_type": "none",
            "duration": 0,
            "started_at": None,
            "finish_at": None,
            "target_temperature": None,
        }
        if preset == "none":
            payload["heating_mode"] = "manuel"
            payload["derogation_type"] = "next_mode"
            payload["duration"] = None
            payload["target_temperature"] = target_temperature
        else:
            payload["heating_mode"] = {
                "home": "at_home",
                "away": "away",
                "sleep": "sleep",
                "freeze": "freeze",
                "geofencing": "geofencing",
            }.get(preset, "manuel")
        await self._async_send_command(thermostat_id, payload)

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

    async def _async_send_command(
        self, thermostat_id: str, payload: dict[str, Any]
    ) -> None:
        await self._async_request(
            "PUT",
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
