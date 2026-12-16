"""Config flow for the APRS-IS integration."""
from __future__ import annotations

import re
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_BEACON_COMMENT,
    CONF_BEACON_INTERVAL,
    CONF_BEACON_SYMBOL,
    CONF_BEACON_TRANSPORT,
    CONF_CALLSIGN,
    CONF_EVENT_RATE_LIMIT,
    CONF_HOST,
    CONF_KISS_BAUDRATE,
    CONF_KISS_CONNECTION,
    CONF_KISS_HOST,
    CONF_KISS_PORT,
    CONF_KISS_RF_PATH,
    CONF_KISS_SERIAL_PORT,
    CONF_PASSCODE,
    CONF_PORT,
    CONF_POSITION_TYPE,
    CONF_STATIONS,
    CONF_TOTP_WINDOW,
    CONF_TX_PRIMARY,
    CONF_WEATHER_STATIONS,
    CONF_WX_BEACON_COMMENT,
    CONF_WX_BEACON_FROM_CALL,
    CONF_WX_BEACON_INTERVAL,
    CONF_WX_BEACON_LATITUDE,
    CONF_WX_BEACON_LONGITUDE,
    CONF_WX_BEACON_TRANSPORT,
    CONF_WX_ENT_HUMIDITY,
    CONF_WX_ENT_LUMINOSITY,
    CONF_WX_ENT_PRESSURE,
    CONF_WX_ENT_RAIN_1H,
    CONF_WX_ENT_RAIN_24H,
    CONF_WX_ENT_RAIN_MIDNIGHT,
    CONF_WX_ENT_TEMP,
    CONF_WX_ENT_WIND_DIR,
    CONF_WX_ENT_WIND_GUST,
    CONF_WX_ENT_WIND_SPEED,
    CONF_WX_STALENESS_ENTITY,
    CONF_WX_STALENESS_MAX_AGE,
    DEFAULT_BEACON_COMMENT,
    DEFAULT_BEACON_INTERVAL,
    DEFAULT_BEACON_SYMBOL,
    DEFAULT_EVENT_RATE_LIMIT,
    DEFAULT_HOST,
    DEFAULT_KISS_BAUDRATE,
    DEFAULT_KISS_PORT,
    DEFAULT_KISS_RF_PATH,
    DEFAULT_PORT,
    DEFAULT_TOTP_WINDOW,
    DEFAULT_TX_PRIMARY,
    DEFAULT_WX_BEACON_INTERVAL,
    DEFAULT_WX_STALENESS_MAX_AGE,
    DOMAIN,
    KISS_BAUDRATES,
    KISS_CONNECTION_NONE,
    KISS_CONNECTION_SERIAL,
    KISS_CONNECTION_TCP,
    POSITION_TYPE_DEVICE_TRACKER,
    POSITION_TYPE_GEO_LOCATION,
    POSITION_TYPE_NONE,
    TOTP_WINDOW_MAX,
    TOTP_WINDOW_MIN,
    TRANSPORT_AUTO,
    TRANSPORT_BOTH,
    TX_PRIMARY_APRS_IS,
    TX_PRIMARY_KISS,
)
from .coordinator import kiss_connection_type
from .totp import (
    TotpStore,
    base_callsign,
    generate_secret,
    matching_step,
    provisioning_uri,
)

_WX_ENTITY_KEYS = (
    CONF_WX_ENT_TEMP,
    CONF_WX_ENT_HUMIDITY,
    CONF_WX_ENT_PRESSURE,
    CONF_WX_ENT_WIND_SPEED,
    CONF_WX_ENT_WIND_DIR,
    CONF_WX_ENT_WIND_GUST,
    CONF_WX_ENT_RAIN_1H,
    CONF_WX_ENT_RAIN_24H,
    CONF_WX_ENT_RAIN_MIDNIGHT,
    CONF_WX_ENT_LUMINOSITY,
)

_CALLSIGN_RE = re.compile(r"^[A-Z0-9]{3,7}(-[A-Z0-9]{1,2})?$", re.IGNORECASE)
_PASSCODE_RE = re.compile(r"^(-1|[0-9]{1,5})$")


def _base(callsign: str) -> str:
    return callsign.split("-")[0].upper()


def _validate_callsign(callsign: str) -> str:
    callsign = callsign.strip().upper()
    if not _CALLSIGN_RE.match(callsign):
        raise ValueError("invalid_callsign")
    return callsign


def _validate_passcode(passcode: str) -> int:
    passcode = passcode.strip()
    if not _PASSCODE_RE.match(passcode):
        raise ValueError("invalid_passcode")
    return int(passcode)


def _optional(key: str, value: Any) -> vol.Optional:
    """An optional field prefilled with value that the user can clear.

    Not default=: the frontend leaves a cleared field out of the submitted data,
    and a default would then put the old value back.
    """
    return vol.Optional(key, description={"suggested_value": value})


_PASSCODE_SELECTOR = selector.TextSelector(
    selector.TextSelectorConfig(
        type=selector.TextSelectorType.PASSWORD, autocomplete="off"
    )
)


# ---------------------------------------------------------------------------
# Initial config flow
# ---------------------------------------------------------------------------

class AprsIsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the initial setup UI."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                callsign = _validate_callsign(user_input[CONF_CALLSIGN])
            except ValueError:
                errors[CONF_CALLSIGN] = "invalid_callsign"
            try:
                passcode = _validate_passcode(user_input[CONF_PASSCODE])
            except ValueError:
                errors[CONF_PASSCODE] = "invalid_passcode"
            if not errors:
                await self.async_set_unique_id(callsign)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=callsign,
                    data={CONF_CALLSIGN: callsign, CONF_PASSCODE: passcode},
                )

        suggested = (user_input or {}).get(CONF_CALLSIGN)
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_CALLSIGN, description={"suggested_value": suggested}
                    ): selector.TextSelector(
                        selector.TextSelectorConfig(autocomplete="off")
                    ),
                    vol.Required(CONF_PASSCODE): _PASSCODE_SELECTOR,
                }
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        entry = self._get_reconfigure_entry()
        current = entry.data

        if user_input is not None:
            callsign = current[CONF_CALLSIGN]
            try:
                callsign = _validate_callsign(user_input[CONF_CALLSIGN])
            except ValueError:
                errors[CONF_CALLSIGN] = "invalid_callsign"
            # The stored passcode is never sent to the form; blank keeps it.
            passcode = current[CONF_PASSCODE]
            if entered := user_input.get(CONF_PASSCODE, "").strip():
                try:
                    passcode = _validate_passcode(entered)
                except ValueError:
                    errors[CONF_PASSCODE] = "invalid_passcode"
            elif _base(callsign) != _base(current[CONF_CALLSIGN]):
                # A passcode is derived from the base callsign.
                errors[CONF_PASSCODE] = "passcode_required"
            if not errors:
                if callsign != entry.unique_id:
                    await self.async_set_unique_id(callsign)
                    self._abort_if_unique_id_configured()
                # The entry's update listener schedules the reload.
                return self.async_update_and_abort(
                    entry,
                    unique_id=callsign,
                    title=callsign,
                    data={CONF_CALLSIGN: callsign, CONF_PASSCODE: passcode},
                )

        suggested = (user_input or current).get(CONF_CALLSIGN)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_CALLSIGN, description={"suggested_value": suggested}
                    ): selector.TextSelector(
                        selector.TextSelectorConfig(autocomplete="off")
                    ),
                    vol.Optional(CONF_PASSCODE): _PASSCODE_SELECTOR,
                }
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> AprsIsOptionsFlow:
        return AprsIsOptionsFlow()


# ---------------------------------------------------------------------------
# Options flow
# ---------------------------------------------------------------------------

class AprsIsOptionsFlow(OptionsFlow):
    """Multi-step options flow."""

    _kiss_options: dict[str, Any]
    # (base callsign, secret) generated by add_totp, saved only once confirmed
    _totp_pending: tuple[str, str]

    # ------------------------------------------------------------------
    # Top-level menu
    # ------------------------------------------------------------------

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "aprs_is", "kiss_tnc", "station_beacon", "wx_beacon",
                "stations", "weather_stations", "totp",
            ],
        )

    # ------------------------------------------------------------------
    # APRS-IS settings
    # ------------------------------------------------------------------

    async def async_step_aprs_is(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            host = user_input.get(CONF_HOST, "").strip()
            updated = {
                **self.config_entry.options,
                CONF_HOST: host,
                CONF_PORT: int(user_input.get(CONF_PORT, DEFAULT_PORT)),
                CONF_EVENT_RATE_LIMIT: int(user_input.get(CONF_EVENT_RATE_LIMIT, DEFAULT_EVENT_RATE_LIMIT)),
            }
            return self.async_create_entry(data=updated)

        current = self.config_entry.options
        return self.async_show_form(
            step_id="aprs_is",
            data_schema=vol.Schema(
                {
                    _optional(CONF_HOST, current.get(CONF_HOST, DEFAULT_HOST)): selector.TextSelector(
                        selector.TextSelectorConfig(autocomplete="off")
                    ),
                    vol.Optional(
                        CONF_PORT,
                        default=current.get(CONF_PORT, DEFAULT_PORT),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=1, max=65535, mode=selector.NumberSelectorMode.BOX
                        )
                    ),
                    vol.Optional(
                        CONF_EVENT_RATE_LIMIT,
                        default=current.get(CONF_EVENT_RATE_LIMIT, DEFAULT_EVENT_RATE_LIMIT),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0, max=100, unit_of_measurement="packets/sec",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                }
            ),
        )

    # ------------------------------------------------------------------
    # KISS TNC settings
    # ------------------------------------------------------------------

    async def async_step_kiss_tnc(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose how the KISS TNC is connected, plus the settings shared by both."""
        current = self.config_entry.options
        if user_input is not None:
            conn = user_input.get(CONF_KISS_CONNECTION, KISS_CONNECTION_NONE)
            self._kiss_options = {
                **current,
                CONF_KISS_CONNECTION: conn,
                CONF_KISS_RF_PATH: user_input.get(CONF_KISS_RF_PATH, "").strip(),
                CONF_TX_PRIMARY: user_input.get(CONF_TX_PRIMARY, DEFAULT_TX_PRIMARY),
            }
            if conn == KISS_CONNECTION_TCP:
                return await self.async_step_kiss_tnc_tcp()
            if conn == KISS_CONNECTION_SERIAL:
                return await self.async_step_kiss_tnc_serial()
            return self._async_save_kiss_options()

        return self.async_show_form(
            step_id="kiss_tnc",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_KISS_CONNECTION,
                        default=kiss_connection_type(current),
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[KISS_CONNECTION_NONE, KISS_CONNECTION_TCP, KISS_CONNECTION_SERIAL],
                            translation_key=CONF_KISS_CONNECTION,
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    ),
                    _optional(CONF_KISS_RF_PATH, current.get(CONF_KISS_RF_PATH, DEFAULT_KISS_RF_PATH)): selector.TextSelector(
                        selector.TextSelectorConfig(autocomplete="off")
                    ),
                    vol.Optional(
                        CONF_TX_PRIMARY,
                        default=current.get(CONF_TX_PRIMARY, DEFAULT_TX_PRIMARY),
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(
                                    value=TX_PRIMARY_APRS_IS, label="APRS-IS (internet)"
                                ),
                                selector.SelectOptionDict(
                                    value=TX_PRIMARY_KISS, label="KISS TNC (RF)"
                                ),
                            ],
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    ),
                }
            ),
        )

    async def async_step_kiss_tnc_tcp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """KISS over TCP (e.g. Direwolf)."""
        if user_input is not None:
            self._kiss_options[CONF_KISS_HOST] = user_input.get(CONF_KISS_HOST, "").strip()
            self._kiss_options[CONF_KISS_PORT] = int(user_input.get(CONF_KISS_PORT, DEFAULT_KISS_PORT))
            return self._async_save_kiss_options()

        current = self.config_entry.options
        return self.async_show_form(
            step_id="kiss_tnc_tcp",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_KISS_HOST,
                        default=current.get(CONF_KISS_HOST, ""),
                    ): selector.TextSelector(
                        selector.TextSelectorConfig(autocomplete="off")
                    ),
                    vol.Optional(
                        CONF_KISS_PORT,
                        default=current.get(CONF_KISS_PORT, DEFAULT_KISS_PORT),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=1, max=65535, mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                }
            ),
        )

    async def async_step_kiss_tnc_serial(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """KISS over a serial port: local, ESPHome serial proxy, or serial server URL."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                baudrate = int(str(user_input.get(CONF_KISS_BAUDRATE, DEFAULT_KISS_BAUDRATE)).strip())
            except ValueError:
                baudrate = 0
            if baudrate <= 0:
                errors[CONF_KISS_BAUDRATE] = "invalid_baudrate"
            else:
                self._kiss_options[CONF_KISS_SERIAL_PORT] = user_input[CONF_KISS_SERIAL_PORT].strip()
                self._kiss_options[CONF_KISS_BAUDRATE] = baudrate
                return self._async_save_kiss_options()

        current = user_input or self.config_entry.options
        return self.async_show_form(
            step_id="kiss_tnc_serial",
            errors=errors,
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_KISS_SERIAL_PORT): selector.SerialPortSelector(),
                        vol.Required(
                            CONF_KISS_BAUDRATE, default=str(DEFAULT_KISS_BAUDRATE)
                        ): selector.SelectSelector(
                            selector.SelectSelectorConfig(
                                options=[str(b) for b in KISS_BAUDRATES],
                                mode=selector.SelectSelectorMode.DROPDOWN,
                                custom_value=True,
                            )
                        ),
                    }
                ),
                {
                    CONF_KISS_SERIAL_PORT: current.get(CONF_KISS_SERIAL_PORT),
                    CONF_KISS_BAUDRATE: str(current.get(CONF_KISS_BAUDRATE, DEFAULT_KISS_BAUDRATE)),
                },
            ),
        )

    def _async_save_kiss_options(self) -> ConfigFlowResult:
        options = self._kiss_options
        if options[CONF_KISS_CONNECTION] != KISS_CONNECTION_SERIAL:
            # HA's serial port list attributes a port to every entry whose options
            # hold one, so drop it rather than leave a stale claim behind.
            options.pop(CONF_KISS_SERIAL_PORT, None)
        return self.async_create_entry(data=options)

    # ------------------------------------------------------------------
    # Station Beacon
    # ------------------------------------------------------------------

    async def async_step_station_beacon(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            updated = {
                **self.config_entry.options,
                CONF_BEACON_INTERVAL: int(user_input.get(CONF_BEACON_INTERVAL, DEFAULT_BEACON_INTERVAL)),
                CONF_BEACON_COMMENT: user_input.get(CONF_BEACON_COMMENT, "").strip(),
                CONF_BEACON_SYMBOL: user_input.get(CONF_BEACON_SYMBOL, DEFAULT_BEACON_SYMBOL).strip(),
                CONF_BEACON_TRANSPORT: user_input.get(CONF_BEACON_TRANSPORT, TRANSPORT_AUTO),
            }
            return self.async_create_entry(data=updated)

        current = self.config_entry.options
        return self.async_show_form(
            step_id="station_beacon",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_BEACON_INTERVAL,
                        default=current.get(CONF_BEACON_INTERVAL, DEFAULT_BEACON_INTERVAL),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0, max=1440, unit_of_measurement="min",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    _optional(CONF_BEACON_COMMENT, current.get(CONF_BEACON_COMMENT, DEFAULT_BEACON_COMMENT)): selector.TextSelector(
                        selector.TextSelectorConfig(autocomplete="off")
                    ),
                    vol.Optional(
                        CONF_BEACON_SYMBOL,
                        default=current.get(CONF_BEACON_SYMBOL, DEFAULT_BEACON_SYMBOL),
                    ): selector.TextSelector(
                        selector.TextSelectorConfig(autocomplete="off")
                    ),
                    vol.Optional(
                        CONF_BEACON_TRANSPORT,
                        default=current.get(CONF_BEACON_TRANSPORT, TRANSPORT_AUTO),
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[TRANSPORT_AUTO, TRANSPORT_BOTH, TX_PRIMARY_APRS_IS, TX_PRIMARY_KISS],
                            mode=selector.SelectSelectorMode.LIST,
                            translation_key="transport",
                        )
                    ),
                }
            ),
        )

    # ------------------------------------------------------------------
    # Stations (unified)
    # ------------------------------------------------------------------

    _edit_callsign: str = ""

    async def async_step_stations(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        existing = self.config_entry.options.get(CONF_STATIONS, [])
        menu_options = ["add_station"]
        if existing:
            menu_options += ["edit_station", "remove_station"]
        return self.async_show_menu(
            step_id="stations",
            menu_options=menu_options,
        )

    async def async_step_add_station(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        login = self.config_entry.data[CONF_CALLSIGN]
        base = _base(login)

        if user_input is not None:
            try:
                callsign = _validate_callsign(user_input[CONF_CALLSIGN])
            except ValueError:
                errors[CONF_CALLSIGN] = "invalid_callsign"
            else:
                existing = list(self.config_entry.options.get(CONF_STATIONS, []))
                if any(s["callsign"].upper() == callsign for s in existing):
                    errors[CONF_CALLSIGN] = "already_configured"
                else:
                    existing.append(
                        {
                            CONF_CALLSIGN: callsign,
                            CONF_POSITION_TYPE: user_input[CONF_POSITION_TYPE],
                        }
                    )
                    return self.async_create_entry(
                        data={**self.config_entry.options, CONF_STATIONS: existing}
                    )

        return self.async_show_form(
            step_id="add_station",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CALLSIGN): selector.TextSelector(
                        selector.TextSelectorConfig(autocomplete="off")
                    ),
                    vol.Required(
                        CONF_POSITION_TYPE, default=POSITION_TYPE_NONE
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                POSITION_TYPE_NONE,
                                POSITION_TYPE_DEVICE_TRACKER,
                                POSITION_TYPE_GEO_LOCATION,
                            ],
                            mode=selector.SelectSelectorMode.LIST,
                            translation_key=CONF_POSITION_TYPE,
                        )
                    ),
                }
            ),
            errors=errors,
            description_placeholders={"base_callsign": base},
        )

    async def async_step_edit_station(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        existing = self.config_entry.options.get(CONF_STATIONS, [])

        if user_input is not None:
            self._edit_callsign = user_input[CONF_CALLSIGN]
            return await self.async_step_edit_station_form()

        return self.async_show_form(
            step_id="edit_station",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CALLSIGN): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[s[CONF_CALLSIGN] for s in existing],
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )

    async def async_step_edit_station_form(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        existing = self.config_entry.options.get(CONF_STATIONS, [])
        current = next(
            s for s in existing if s[CONF_CALLSIGN].upper() == self._edit_callsign.upper()
        )

        if user_input is not None:
            updated = [
                {**s, CONF_POSITION_TYPE: user_input[CONF_POSITION_TYPE]}
                if s[CONF_CALLSIGN].upper() == self._edit_callsign.upper()
                else s
                for s in existing
            ]
            return self.async_create_entry(
                data={**self.config_entry.options, CONF_STATIONS: updated}
            )

        return self.async_show_form(
            step_id="edit_station_form",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_POSITION_TYPE,
                        default=current.get(CONF_POSITION_TYPE, POSITION_TYPE_NONE),
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                POSITION_TYPE_NONE,
                                POSITION_TYPE_DEVICE_TRACKER,
                                POSITION_TYPE_GEO_LOCATION,
                            ],
                            mode=selector.SelectSelectorMode.LIST,
                            translation_key=CONF_POSITION_TYPE,
                        )
                    ),
                }
            ),
            description_placeholders={"callsign": self._edit_callsign},
        )

    async def async_step_remove_station(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        existing = self.config_entry.options.get(CONF_STATIONS, [])

        if user_input is not None:
            to_remove = user_input[CONF_CALLSIGN]
            updated = [
                s for s in existing if s[CONF_CALLSIGN].upper() != to_remove.upper()
            ]
            return self.async_create_entry(
                data={**self.config_entry.options, CONF_STATIONS: updated}
            )

        return self.async_show_form(
            step_id="remove_station",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CALLSIGN): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[s[CONF_CALLSIGN] for s in existing],
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )

    # ------------------------------------------------------------------
    # Weather stations
    # ------------------------------------------------------------------

    async def async_step_weather_stations(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        existing = self.config_entry.options.get(CONF_WEATHER_STATIONS, [])
        menu_options = ["add_weather_station"]
        if existing:
            menu_options.append("remove_weather_station")
        return self.async_show_menu(
            step_id="weather_stations",
            menu_options=menu_options,
        )

    async def async_step_add_weather_station(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                callsign = _validate_callsign(user_input[CONF_CALLSIGN])
            except ValueError:
                errors[CONF_CALLSIGN] = "invalid_callsign"
            else:
                existing = list(
                    self.config_entry.options.get(CONF_WEATHER_STATIONS, [])
                )
                if any(s[CONF_CALLSIGN].upper() == callsign for s in existing):
                    errors[CONF_CALLSIGN] = "already_configured"
                else:
                    existing.append({CONF_CALLSIGN: callsign})
                    return self.async_create_entry(
                        data={
                            **self.config_entry.options,
                            CONF_WEATHER_STATIONS: existing,
                        }
                    )

        return self.async_show_form(
            step_id="add_weather_station",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CALLSIGN): selector.TextSelector(
                        selector.TextSelectorConfig(autocomplete="off")
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_remove_weather_station(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        existing = self.config_entry.options.get(CONF_WEATHER_STATIONS, [])

        if user_input is not None:
            to_remove = user_input[CONF_CALLSIGN]
            updated = [
                s for s in existing if s[CONF_CALLSIGN].upper() != to_remove.upper()
            ]
            return self.async_create_entry(
                data={**self.config_entry.options, CONF_WEATHER_STATIONS: updated}
            )

        return self.async_show_form(
            step_id="remove_weather_station",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CALLSIGN): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[s[CONF_CALLSIGN] for s in existing],
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )

    # ------------------------------------------------------------------
    # WX beacon
    # ------------------------------------------------------------------

    async def async_step_wx_beacon(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            new_options = dict(self.config_entry.options)
            new_options[CONF_WX_BEACON_INTERVAL] = int(user_input[CONF_WX_BEACON_INTERVAL])
            new_options[CONF_WX_STALENESS_MAX_AGE] = int(user_input[CONF_WX_STALENESS_MAX_AGE])
            from_call = user_input.get(CONF_WX_BEACON_FROM_CALL, "").strip().upper()
            if from_call:
                new_options[CONF_WX_BEACON_FROM_CALL] = from_call
            else:
                new_options.pop(CONF_WX_BEACON_FROM_CALL, None)
            new_options[CONF_WX_BEACON_COMMENT] = user_input.get(CONF_WX_BEACON_COMMENT, "").strip()
            for key in (CONF_WX_BEACON_LATITUDE, CONF_WX_BEACON_LONGITUDE):
                if (val := user_input.get(key)) is not None:
                    new_options[key] = float(val)
                else:
                    new_options.pop(key, None)
            for key in _WX_ENTITY_KEYS:
                val = user_input.get(key)
                if val:
                    new_options[key] = val
                else:
                    new_options.pop(key, None)
            staleness = user_input.get(CONF_WX_STALENESS_ENTITY)
            if staleness:
                new_options[CONF_WX_STALENESS_ENTITY] = staleness
            else:
                new_options.pop(CONF_WX_STALENESS_ENTITY, None)
            new_options[CONF_WX_BEACON_TRANSPORT] = user_input.get(CONF_WX_BEACON_TRANSPORT, TRANSPORT_AUTO)
            return self.async_create_entry(data=new_options)

        current = self.config_entry.options

        return self.async_show_form(
            step_id="wx_beacon",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_WX_BEACON_INTERVAL,
                        default=current.get(CONF_WX_BEACON_INTERVAL, DEFAULT_WX_BEACON_INTERVAL),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0, max=1440, unit_of_measurement="min",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    _optional(CONF_WX_BEACON_FROM_CALL, current.get(CONF_WX_BEACON_FROM_CALL, "")): selector.TextSelector(
                        selector.TextSelectorConfig(autocomplete="off")
                    ),
                    _optional(CONF_WX_BEACON_COMMENT, current.get(CONF_WX_BEACON_COMMENT, "Home Assistant")): selector.TextSelector(
                        selector.TextSelectorConfig(autocomplete="off")
                    ),
                    _optional(CONF_WX_BEACON_LATITUDE, current.get(CONF_WX_BEACON_LATITUDE)): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=-90, max=90, step="any",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    _optional(CONF_WX_BEACON_LONGITUDE, current.get(CONF_WX_BEACON_LONGITUDE)): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=-180, max=180, step="any",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    _optional(CONF_WX_ENT_TEMP, current.get(CONF_WX_ENT_TEMP)): selector.EntitySelector(),
                    _optional(CONF_WX_ENT_HUMIDITY, current.get(CONF_WX_ENT_HUMIDITY)): selector.EntitySelector(),
                    _optional(CONF_WX_ENT_PRESSURE, current.get(CONF_WX_ENT_PRESSURE)): selector.EntitySelector(),
                    _optional(CONF_WX_ENT_WIND_DIR, current.get(CONF_WX_ENT_WIND_DIR)): selector.EntitySelector(),
                    _optional(CONF_WX_ENT_WIND_SPEED, current.get(CONF_WX_ENT_WIND_SPEED)): selector.EntitySelector(),
                    _optional(CONF_WX_ENT_WIND_GUST, current.get(CONF_WX_ENT_WIND_GUST)): selector.EntitySelector(),
                    _optional(CONF_WX_ENT_RAIN_1H, current.get(CONF_WX_ENT_RAIN_1H)): selector.EntitySelector(),
                    _optional(CONF_WX_ENT_RAIN_24H, current.get(CONF_WX_ENT_RAIN_24H)): selector.EntitySelector(),
                    _optional(CONF_WX_ENT_RAIN_MIDNIGHT, current.get(CONF_WX_ENT_RAIN_MIDNIGHT)): selector.EntitySelector(),
                    _optional(CONF_WX_ENT_LUMINOSITY, current.get(CONF_WX_ENT_LUMINOSITY)): selector.EntitySelector(),
                    _optional(CONF_WX_STALENESS_ENTITY, current.get(CONF_WX_STALENESS_ENTITY)): selector.EntitySelector(),
                    vol.Optional(
                        CONF_WX_STALENESS_MAX_AGE,
                        default=current.get(CONF_WX_STALENESS_MAX_AGE, DEFAULT_WX_STALENESS_MAX_AGE),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=1, max=120, unit_of_measurement="min",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Optional(
                        CONF_WX_BEACON_TRANSPORT,
                        default=current.get(CONF_WX_BEACON_TRANSPORT, TRANSPORT_AUTO),
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[TRANSPORT_AUTO, TRANSPORT_BOTH, TX_PRIMARY_APRS_IS, TX_PRIMARY_KISS],
                            mode=selector.SelectSelectorMode.LIST,
                            translation_key="transport",
                        )
                    ),
                }
            ),
        )

    # ------------------------------------------------------------------
    # TOTP message authentication
    # ------------------------------------------------------------------
    # Secrets live in the coordinator's private TotpStore, not in options, so
    # these steps finish with the options unchanged (no reload or reconnect).

    def _totp_store(self) -> TotpStore | None:
        if self.config_entry.state is not ConfigEntryState.LOADED:
            return None
        return self.config_entry.runtime_data.totp

    async def async_step_totp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if (store := self._totp_store()) is None:
            return self.async_abort(reason="not_loaded")
        users = store.callsigns()
        menu_options = ["add_totp"]
        if users:
            menu_options.append("remove_totp")
        menu_options.append("totp_settings")
        return self.async_show_menu(
            step_id="totp",
            menu_options=menu_options,
            description_placeholders={"users": ", ".join(users) if users else "none"},
        )

    async def async_step_totp_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                data={
                    **self.config_entry.options,
                    CONF_TOTP_WINDOW: int(user_input[CONF_TOTP_WINDOW]),
                }
            )
        current = self.config_entry.options.get(CONF_TOTP_WINDOW, DEFAULT_TOTP_WINDOW)
        return self.async_show_form(
            step_id="totp_settings",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_TOTP_WINDOW, default=current): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=TOTP_WINDOW_MIN,
                            max=TOTP_WINDOW_MAX,
                            step=1,
                            unit_of_measurement="min",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                }
            ),
        )

    async def async_step_add_totp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if (store := self._totp_store()) is None:
            return self.async_abort(reason="not_loaded")
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                callsign = _validate_callsign(user_input[CONF_CALLSIGN])
            except ValueError:
                errors[CONF_CALLSIGN] = "invalid_callsign"
            else:
                base = base_callsign(callsign)
                if store.has(base):
                    errors[CONF_CALLSIGN] = "already_configured"
                else:
                    self._totp_pending = (base, generate_secret())
                    return await self.async_step_totp_confirm()

        return self.async_show_form(
            step_id="add_totp",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CALLSIGN): selector.TextSelector(
                        selector.TextSelectorConfig(autocomplete="off")
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_totp_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if (store := self._totp_store()) is None:
            return self.async_abort(reason="not_loaded")
        base, secret = self._totp_pending
        errors: dict[str, str] = {}

        if user_input is not None:
            code = str(user_input.get("code", "")).replace(" ", "").strip()
            window = self.config_entry.options.get(CONF_TOTP_WINDOW, DEFAULT_TOTP_WINDOW)
            if matching_step(secret, code, window_minutes=window) is not None:
                await store.async_add(base, secret)
                return self.async_create_entry(data=dict(self.config_entry.options))
            errors["code"] = "invalid_code"

        return self.async_show_form(
            step_id="totp_confirm",
            data_schema=vol.Schema(
                {
                    vol.Optional("qr_code"): selector.QrCodeSelector(
                        selector.QrCodeSelectorConfig(
                            data=provisioning_uri(secret, base),
                            scale=6,
                            error_correction_level=selector.QrErrorCorrectionLevel.QUARTILE,
                        )
                    ),
                    vol.Required("code"): selector.TextSelector(
                        selector.TextSelectorConfig(autocomplete="one-time-code")
                    ),
                }
            ),
            description_placeholders={"callsign": base, "secret": secret},
            errors=errors,
        )

    async def async_step_remove_totp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if (store := self._totp_store()) is None:
            return self.async_abort(reason="not_loaded")

        if user_input is not None:
            await store.async_remove(user_input[CONF_CALLSIGN])
            return self.async_create_entry(data=dict(self.config_entry.options))

        return self.async_show_form(
            step_id="remove_totp",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CALLSIGN): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=store.callsigns(),
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )
