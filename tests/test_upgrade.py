"""Upgrade safety: a KISS-over-TCP entry saved by a release before serial support.

Those releases stored only kiss_host / kiss_port / kiss_rf_path / tx_primary in
entry.options, with no connection type. These tests load such an entry with the
real coordinator (no network mocks) against a fake TNC on a local TCP port, and
check that it connects, receives, transmits, and survives the options flow.
"""
import asyncio
from collections.abc import AsyncIterator

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.aprs_is.const import (
    APRS_TOCALL,
    CONF_CALLSIGN,
    CONF_HOST,
    CONF_KISS_CONNECTION,
    CONF_KISS_HOST,
    CONF_KISS_PORT,
    CONF_KISS_RF_PATH,
    CONF_KISS_SERIAL_PORT,
    CONF_PASSCODE,
    CONF_STATIONS,
    CONF_TX_PRIMARY,
    DOMAIN,
    KISS_CONNECTION_TCP,
    TX_PRIMARY_KISS,
)
from custom_components.aprs_is.kiss import encode_ax25_ui, encode_kiss_frame

_INBOUND = encode_kiss_frame(
    encode_ax25_ui("W1ABC-9", "APRS", ["WIDE1-1"], b"!4903.50N/07201.75W>mobile")
)


class FakeTnc:
    """A KISS-over-TCP TNC (like Direwolf's KISSPORT) on 127.0.0.1."""

    def __init__(self) -> None:
        self.received = bytearray()
        self.got_frame = asyncio.Event()
        self.server: asyncio.Server | None = None

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(_INBOUND)
        await writer.drain()
        while data := await reader.read(1024):
            self.received.extend(data)
            if self.received.count(0xC0) >= 2:
                self.got_frame.set()
        writer.close()

    @property
    def port(self) -> int:
        return self.server.sockets[0].getsockname()[1]


@pytest.fixture
async def tnc(socket_enabled) -> AsyncIterator[FakeTnc]:
    fake = FakeTnc()
    fake.server = await asyncio.start_server(fake._client, "127.0.0.1", 0)
    yield fake
    fake.server.close()
    await fake.server.wait_closed()


def _legacy_options(port: int) -> dict:
    """Options exactly as the pre-serial release saved them (no kiss_connection)."""
    return {
        CONF_HOST: "",  # APRS-IS off, so nothing leaves the machine
        CONF_KISS_HOST: "127.0.0.1",
        CONF_KISS_PORT: port,
        CONF_KISS_RF_PATH: "WIDE1-1",
        CONF_TX_PRIMARY: TX_PRIMARY_KISS,
        CONF_STATIONS: [{"callsign": "W1ABC-9", "position_type": "none"}],
    }


async def _setup(hass: HomeAssistant, options: dict) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="KE5YIM",
        title="KE5YIM",
        data={CONF_CALLSIGN: "KE5YIM", CONF_PASSCODE: 12345},
        options=options,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _wait_for(predicate, timeout: float = 5) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


def _kiss_connection_state(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_kiss_connection"
    )
    assert entity_id, "KISS TNC connection sensor missing"
    return hass.states.get(entity_id).state


async def test_legacy_tcp_entry_connects_receives_and_transmits(hass: HomeAssistant, tnc):
    entry = await _setup(hass, _legacy_options(tnc.port))
    coordinator = entry.runtime_data
    assert entry.state is ConfigEntryState.LOADED
    assert CONF_KISS_CONNECTION not in entry.options
    assert coordinator.kiss_connection == KISS_CONNECTION_TCP
    assert coordinator.kiss_configured

    # Connects and receives a frame from the TNC
    await _wait_for(lambda: coordinator.kiss_rx_packets == 1)
    await hass.async_block_till_done()
    assert coordinator.kiss_connected
    assert _kiss_connection_state(hass, entry) == "connected"

    # Same KISS device as before, still labelled TCP
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    kiss = [d for d in devices if (DOMAIN, f"{entry.entry_id}_kiss_tnc") in d.identifiers]
    assert [d.model for d in kiss] == ["TCP KISS"]

    # Transmits through the normal outbound path (tx primary = KISS TNC)
    await coordinator._send("KE5YIM>APRS:>hello over tcp")
    async with asyncio.timeout(5):
        await tnc.got_frame.wait()
    assert bytes(tnc.received) == encode_kiss_frame(
        encode_ax25_ui("KE5YIM", APRS_TOCALL, ["WIDE1-1"], b">hello over tcp")
    )
    assert coordinator.kiss_tx_packets == 1

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert not coordinator.kiss_connected


async def test_legacy_tcp_entry_resaved_in_options_flow_keeps_working(
    hass: HomeAssistant, tnc
):
    """Opening and saving KISS settings with the defaults keeps the TCP setup."""
    entry = await _setup(hass, _legacy_options(tnc.port))
    await _wait_for(lambda: entry.runtime_data.kiss_connected)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "kiss_tnc"}
    )
    assert result["step_id"] == "kiss_tnc"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_KISS_RF_PATH: "WIDE1-1"}
    )
    # Defaulted to TCP, so the TCP page comes next, prefilled with the saved host/port
    assert result["step_id"] == "kiss_tnc_tcp"
    defaults = {str(k): k.default() for k in result["data_schema"].schema}
    assert defaults == {CONF_KISS_HOST: "127.0.0.1", CONF_KISS_PORT: tnc.port}
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    expected = {**_legacy_options(tnc.port), CONF_KISS_CONNECTION: KISS_CONNECTION_TCP}
    assert dict(entry.options) == expected
    assert CONF_KISS_SERIAL_PORT not in entry.options

    # The options update restarted the connection; it comes back on its own
    coordinator = entry.runtime_data
    await _wait_for(lambda: coordinator.kiss_connected)
    await hass.async_block_till_done()
    assert _kiss_connection_state(hass, entry) == "connected"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_legacy_entry_without_kiss_host_stays_disabled(hass: HomeAssistant):
    """An entry that never set up a TNC gets no KISS device or connection."""
    entry = await _setup(hass, {CONF_HOST: "", CONF_KISS_RF_PATH: "WIDE1-1,WIDE2-1"})
    coordinator = entry.runtime_data
    assert not coordinator.kiss_configured
    assert coordinator._kiss_connect_task is None
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert not any((DOMAIN, f"{entry.entry_id}_kiss_tnc") in d.identifiers for d in devices)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
