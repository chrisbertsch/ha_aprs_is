"""End-to-end setup tests: config entry lifecycle, entities, device tree, flows.

The network layer is mocked out (coordinator start/stop/reconnect), so these tests
exercise the HA-facing side of the integration against a real in-memory HA instance.
They also fail on any HA "Detected that custom integration ..." deprecation report,
so new HA deprecations show up in CI before they become breakages.
"""
import logging
from unittest.mock import AsyncMock, patch

import aprslib
import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant.common import MockConfigEntry

from custom_components.aprs_is.const import (
    CONF_CALLSIGN,
    CONF_HOST,
    CONF_KISS_HOST,
    CONF_KISS_PORT,
    CONF_PASSCODE,
    CONF_PORT,
    CONF_STATIONS,
    CONF_WEATHER_STATIONS,
    DOMAIN,
)
from custom_components.aprs_is.coordinator import AprsIsCoordinator, _classify_packet

_OPTIONS = {
    CONF_HOST: "rotate.aprs.net",
    CONF_PORT: 14580,
    CONF_KISS_HOST: "127.0.0.1",
    CONF_KISS_PORT: 8001,
    CONF_STATIONS: [
        {"callsign": "W1ABC-9", "position_type": "device_tracker"},
        {"callsign": "W1GEO", "position_type": "geo_location"},
        {"callsign": "KE5YIM-7", "position_type": "none"},
    ],
    CONF_WEATHER_STATIONS: [{"callsign": "W1WX"}],
}

_PACKETS = [
    "W1ABC-9>APRS,TCPIP*:!4903.50N/07201.75W>088/036/A=001234 mobile",
    "W1GEO>APRS,TCPIP*:!4903.50N/07201.75W-home",
    "W1WX>APRS,TCPIP*:@092345z4903.50N/07201.75W_220/004g005t077r000p000P000h50b09900wRSW",
]

_SERVICES = {
    "delete_object",
    "send_announcement",
    "send_bulletin",
    "send_message",
    "send_object",
    "send_position",
    "send_wx_report",
    "send_wx_report_from_entities",
}



@pytest.fixture
def mock_network():
    """Stub out all TCP activity; yields the (async_start, async_reconnect) mocks."""
    with (
        patch.object(AprsIsCoordinator, "async_start", AsyncMock()) as start,
        patch.object(AprsIsCoordinator, "async_stop", AsyncMock()),
        patch.object(AprsIsCoordinator, "async_reconnect", AsyncMock()) as reconnect,
    ):
        yield start, reconnect


@pytest.fixture(autouse=True)
def no_deprecation_reports(caplog):
    """Fail the test if HA reports deprecated usage by this integration."""
    yield
    # caplog.records only holds the current (teardown) phase; check setup + call.
    records = caplog.get_records("setup") + caplog.get_records("call")
    reports = [
        r.getMessage()
        for r in records
        if r.levelno >= logging.WARNING
        and "custom integration 'aprs_is'" in r.getMessage()
        and "Detected" in r.getMessage()
    ]
    assert not reports, reports


async def _setup_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="KE5YIM",
        title="KE5YIM",
        data={CONF_CALLSIGN: "KE5YIM", CONF_PASSCODE: 12345},
        options=_OPTIONS,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _assert_device_tree(hass: HomeAssistant, entry: MockConfigEntry, login: str) -> list:
    """Exactly one connection device for `login`; every other device hangs off it."""
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    conn = [d for d in devices if (DOMAIN, login) in d.identifiers]
    assert len(conn) == 1, [d.identifiers for d in devices]
    assert conn[0].name == f"{login} APRS-IS"
    assert conn[0].model == "Connection"
    assert conn[0].via_device_id is None
    children = [d for d in devices if d.id != conn[0].id]
    assert children
    for d in children:
        assert d.via_device_id == conn[0].id, d.name
    return devices


async def test_setup_creates_entities_devices_and_services(hass, mock_network):
    entry = await _setup_entry(hass)
    assert entry.state is ConfigEntryState.LOADED

    devices = _assert_device_tree(hass, entry, "KE5YIM")
    assert {d.name for d in devices} == {
        "KE5YIM APRS-IS",
        "KE5YIM KISS TNC",
        "W1ABC-9",
        "W1GEO",
        "KE5YIM-7",
        "W1WX",
    }
    assert set(hass.services.async_services().get(DOMAIN, {})) == _SERVICES

    for entity_id in (
        "sensor.ke5yim_aprs_is_connection",
        "sensor.ke5yim_kiss_tnc_connection",
        "sensor.w1abc_9_symbol",
        "sensor.ke5yim_7_last_seen",
        "sensor.w1wx_temperature",
        "weather.w1wx",
        "device_tracker.w1abc_9_location",
        "geo_location.w1geo_location",
    ):
        assert hass.states.get(entity_id) is not None, entity_id

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    # Actions are registered in async_setup and stay registered after unload.
    assert set(hass.services.async_services().get(DOMAIN, {})) == _SERVICES


async def test_action_routes_to_loaded_coordinator(hass, mock_network):
    entry = await _setup_entry(hass)
    with patch.object(
        AprsIsCoordinator, "async_send_message", AsyncMock()
    ) as send:
        await hass.services.async_call(
            DOMAIN, "send_message", {"to": "W1ABC-9", "message": "hi"}, blocking=True
        )
    send.assert_awaited_once()
    assert send.await_args.kwargs["to"] == "W1ABC-9"
    assert entry.state is ConfigEntryState.LOADED


async def test_action_after_unload_raises(hass, mock_network):
    entry = await _setup_entry(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch.object(AprsIsCoordinator, "async_send_message", AsyncMock()) as send,
        pytest.raises(ServiceValidationError, match="No APRS-IS integration is loaded"),
    ):
        await hass.services.async_call(
            DOMAIN, "send_message", {"to": "W1ABC-9", "message": "hi"}, blocking=True
        )
    send.assert_not_awaited()


async def test_action_ignores_unloaded_entry_with_matching_callsign(hass, mock_network):
    """A second, unloaded entry must not be picked even if its callsign matches."""
    entry = await _setup_entry(hass)
    other = MockConfigEntry(
        domain=DOMAIN, unique_id="W9ZZZ", data={CONF_CALLSIGN: "W9ZZZ", CONF_PASSCODE: 1}
    )
    other.add_to_hass(hass)  # never set up: NOT_LOADED, no runtime_data

    with pytest.raises(ServiceValidationError, match="base callsign W9ZZZ"):
        await hass.services.async_call(
            DOMAIN,
            "send_message",
            {"to": "W1ABC-9", "message": "hi", "from_call": "W9ZZZ-5"},
            blocking=True,
        )
    assert entry.state is ConfigEntryState.LOADED


async def test_packets_update_entities(hass, mock_network):
    entry = await _setup_entry(hass)
    coordinator = entry.runtime_data
    coordinator._connected = True

    for raw in _PACKETS:
        packet = aprslib.parse(raw)
        packet["_type"] = _classify_packet(packet)
        await coordinator._process_packet(packet, raw)
    await hass.async_block_till_done()

    tracker = hass.states.get("device_tracker.w1abc_9_location")
    assert tracker.attributes["latitude"] == pytest.approx(49.0583, abs=1e-3)
    assert tracker.attributes["longitude"] == pytest.approx(-72.0292, abs=1e-3)
    assert hass.states.get("sensor.w1abc_9_symbol").state == "Car"
    assert hass.states.get("sensor.w1abc_9_packets_received").state == "1"

    assert hass.states.get("geo_location.w1geo_location").state != "unavailable"

    # 77 °F in the packet; aprslib gives °C, HA displays in the test instance's units.
    assert float(hass.states.get("sensor.w1wx_temperature").state) == pytest.approx(25.0, abs=0.1)
    assert float(hass.states.get("sensor.w1wx_humidity").state) == 50
    assert float(hass.states.get("weather.w1wx").attributes["temperature"]) == pytest.approx(25.0, abs=0.1)


async def test_options_change_reloads_platforms_without_restarting(hass, mock_network):
    start, reconnect = mock_network
    entry = await _setup_entry(hass)
    coordinator = entry.runtime_data

    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_WEATHER_STATIONS: []}
    )
    await hass.async_block_till_done()

    assert entry.runtime_data is coordinator
    assert start.call_count == 1
    assert reconnect.call_count == 1
    devices = _assert_device_tree(hass, entry, "KE5YIM")
    assert not any((DOMAIN, "W1WX") in d.identifiers for d in devices)
    assert hass.states.get("weather.w1wx") is None


async def test_options_flow_menu_and_save(hass, mock_network):
    entry = await _setup_entry(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == [
        "aprs_is", "kiss_tnc", "station_beacon", "wx_beacon", "stations", "weather_stations", "totp",
    ]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "aprs_is"}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    _assert_device_tree(hass, entry, "KE5YIM")


async def test_reconfigure_new_callsign_reloads_and_replaces_connection_device(
    hass, mock_network
):
    start, _ = mock_network
    entry = await _setup_entry(hass)
    coordinator = entry.runtime_data

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CALLSIGN: "ke5yim-1", CONF_PASSCODE: "12345"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()

    assert entry.runtime_data is not coordinator  # full reload
    assert start.call_count == 2
    assert entry.unique_id == "KE5YIM-1"
    assert entry.title == "KE5YIM-1"
    assert entry.data[CONF_CALLSIGN] == "KE5YIM-1"
    devices = _assert_device_tree(hass, entry, "KE5YIM-1")
    assert not any((DOMAIN, "KE5YIM") in d.identifiers for d in devices)


async def test_reconfigure_passcode_only_reloads(hass, mock_network):
    start, _ = mock_network
    entry = await _setup_entry(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CALLSIGN: "KE5YIM", CONF_PASSCODE: "-1"}
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()

    assert start.call_count == 2
    assert entry.data[CONF_PASSCODE] == -1
    _assert_device_tree(hass, entry, "KE5YIM")


async def test_reconfigure_to_existing_entry_aborts(hass, mock_network):
    entry = await _setup_entry(hass)
    other = MockConfigEntry(
        domain=DOMAIN, unique_id="KE5YIM-5", data={CONF_CALLSIGN: "KE5YIM-5", CONF_PASSCODE: 1}
    )
    other.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CALLSIGN: "KE5YIM-5", CONF_PASSCODE: "12345"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_CALLSIGN] == "KE5YIM"


async def test_user_flow_shows_form(hass):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
