"""A KISS TNC without APRS-IS, using the real coordinator and a fake TNC."""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.aprs_is.const import (
    CONF_BEACON_INTERVAL,
    CONF_BEACON_TRANSPORT,
    CONF_HOST,
    CONF_KISS_CONNECTION,
    CONF_KISS_RF_PATH,
    CONF_PASSCODE,
    CONF_PORT,
    CONF_STATIONS,
    CONF_WEATHER_STATIONS,
    CONF_WX_BEACON_INTERVAL,
    CONF_WX_BEACON_TRANSPORT,
    CONF_WX_ENT_TEMP,
    KISS_CONNECTION_NONE,
    TRANSPORT_AUTO,
    TRANSPORT_BOTH,
    TX_PRIMARY_APRS_IS,
    TX_PRIMARY_KISS,
)
from custom_components.aprs_is.coordinator import AprsIsCoordinator

from .test_coordinator import _make_coordinator
from .test_upgrade import _legacy_options, _setup, _wait_for, tnc  # noqa: F401

_STATIONS = {
    CONF_STATIONS: [
        {"callsign": "W1ABC-9", "position_type": "device_tracker"},
        {"callsign": "W1GEO", "position_type": "geo_location"},
    ],
    CONF_WEATHER_STATIONS: [{"callsign": "W1WX"}],
}
_STATION_ENTITIES = (
    "sensor.w1abc_9_packets_received",
    "device_tracker.w1abc_9_location",
    "geo_location.w1geo_location",
    "sensor.w1wx_temperature",
    "weather.w1wx",
)


async def _unload(hass: HomeAssistant, entry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_entities_follow_the_tnc(hass: HomeAssistant, tnc):  # noqa: F811
    entry = await _setup(hass, {**_legacy_options(tnc.port), **_STATIONS})
    coordinator = entry.runtime_data
    await _wait_for(lambda: coordinator.kiss_rx_packets == 1)
    await hass.async_block_till_done()

    assert not coordinator.connected
    for entity_id in _STATION_ENTITIES:
        assert hass.states.get(entity_id).state != "unavailable", entity_id
    assert hass.states.get("sensor.w1abc_9_packets_received").state == "1"
    tracker = hass.states.get("device_tracker.w1abc_9_location")
    assert tracker.attributes["latitude"] == pytest.approx(49.0583, abs=1e-3)
    assert hass.states.get("sensor.ke5yim_aprs_is_connection").state == "disconnected"

    # TNC switched off too: the entities are told, without any further packet
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_KISS_CONNECTION: KISS_CONNECTION_NONE}
    )
    await hass.async_block_till_done()
    for entity_id in _STATION_ENTITIES:
        assert hass.states.get(entity_id).state == "unavailable", entity_id
    await _unload(hass, entry)


async def test_beacons_transmit(hass: HomeAssistant, tnc):  # noqa: F811
    hass.states.async_set("sensor.temp", "77", {"unit_of_measurement": "°F"})
    entry = await _setup(hass, {
        **_legacy_options(tnc.port),
        CONF_BEACON_INTERVAL: 30,
        CONF_BEACON_TRANSPORT: TX_PRIMARY_KISS,
        CONF_WX_BEACON_INTERVAL: 30,
        CONF_WX_BEACON_TRANSPORT: TX_PRIMARY_KISS,
        CONF_WX_ENT_TEMP: "sensor.temp",
    })
    await _wait_for(lambda: entry.runtime_data.kiss_tx_packets == 2)
    await _wait_for(lambda: b"_.../...g...t077h.." in tnc.received)
    assert entry.runtime_data.last_beacon_at is not None
    assert entry.runtime_data.tx_wx_beacon_packets == 1
    await _unload(hass, entry)


async def test_disabling_aprs_is_stops_its_loop_and_updates_entities(hass: HomeAssistant):
    async def connected(self) -> None:
        self._connected = True
        self._notify_callbacks({"type": "connection_status"})
        await asyncio.Event().wait()

    with patch.object(AprsIsCoordinator, "_connect_and_listen", connected):
        entry = await _setup(
            hass, {CONF_HOST: "example.invalid", CONF_PORT: 10152, **_STATIONS}
        )
        coordinator = entry.runtime_data
        await _wait_for(lambda: coordinator.connected)
        await hass.async_block_till_done()
        state = hass.states.get("sensor.ke5yim_aprs_is_connection")
        assert state.state == "connected"
        assert state.attributes["server"] == "example.invalid"
        assert state.attributes["port"] == 10152

        hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_HOST: ""}
        )
        await hass.async_block_till_done()
        assert coordinator._connect_task is None
        assert coordinator._beacon_task is None
        assert hass.states.get("sensor.ke5yim_aprs_is_connection").state == "disconnected"
        assert hass.states.get("weather.w1wx").state == "unavailable"
        await _unload(hass, entry)


@pytest.mark.parametrize(
    ("aprs_is", "kiss", "passcode", "usable"),
    [
        (True, False, 12345, {TRANSPORT_AUTO, TRANSPORT_BOTH, TX_PRIMARY_APRS_IS}),
        (True, False, -1, set()),
        (True, True, -1, {TRANSPORT_AUTO, TRANSPORT_BOTH, TX_PRIMARY_KISS}),
        (False, True, 12345, {TRANSPORT_AUTO, TRANSPORT_BOTH, TX_PRIMARY_KISS}),
        (False, False, 12345, set()),
    ],
)
async def test_can_transmit(hass: HomeAssistant, aprs_is, kiss, passcode, usable):
    coord = _make_coordinator(
        hass, options=_legacy_options(8001), data={CONF_PASSCODE: passcode}
    )
    coord._connected = aprs_is
    coord._writer = MagicMock() if aprs_is else None
    coord._kiss_connected = kiss
    transports = (TRANSPORT_AUTO, TRANSPORT_BOTH, TX_PRIMARY_APRS_IS, TX_PRIMARY_KISS)
    assert {t for t in transports if coord._can_transmit(t)} == usable


async def test_empty_rf_path_transmits_direct(hass: HomeAssistant):
    coord = _make_coordinator(hass, options={CONF_KISS_RF_PATH: ""})
    coord._kiss_raw_write = AsyncMock()
    with patch(
        "custom_components.aprs_is.coordinator.encode_ax25_ui", return_value=b""
    ) as encode:
        await coord._kiss_write_packet("KE5YIM>APZHA,TCPIP*:>hi")
    assert encode.call_args.args[2] == []
