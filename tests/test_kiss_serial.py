"""KISS TNC over a serial port (serialx): connection type, transport, options flow."""
import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant.common import MockConfigEntry

from custom_components.aprs_is.const import (
    APRS_TOCALL,
    CONF_CALLSIGN,
    CONF_HOST,
    CONF_KISS_BAUDRATE,
    CONF_KISS_CONNECTION,
    CONF_KISS_HOST,
    CONF_KISS_PORT,
    CONF_KISS_SERIAL_PORT,
    CONF_PASSCODE,
    CONF_STATIONS,
    DOMAIN,
    KISS_CONNECTION_NONE,
    KISS_CONNECTION_SERIAL,
    KISS_CONNECTION_TCP,
)
from custom_components.aprs_is.coordinator import (
    AprsIsCoordinator,
    kiss_connection_type,
    redact_port_url,
)
from custom_components.aprs_is.kiss import encode_ax25_ui, encode_kiss_frame

from .test_setup import _setup_entry


@pytest.fixture
def no_io():
    """Stub out coordinator I/O for the options-flow tests.

    Not test_setup's `mock_network`: importing a fixture under that name would
    shadow pytest-homeassistant's autouse `mock_network` and make ours autouse.
    """
    with (
        patch.object(AprsIsCoordinator, "async_start", AsyncMock()),
        patch.object(AprsIsCoordinator, "async_stop", AsyncMock()),
        patch.object(AprsIsCoordinator, "async_reconnect", AsyncMock()),
    ):
        yield


def _coordinator(hass: HomeAssistant, options: dict) -> AprsIsCoordinator:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_CALLSIGN: "KE5YIM", CONF_PASSCODE: "12345"},
        options=options,
    )
    entry.add_to_hass(hass)
    return AprsIsCoordinator(hass, entry)


# ---------------------------------------------------------------------------
# Connection type
# ---------------------------------------------------------------------------

class TestKissConnectionType:
    def test_legacy_entry_with_host_is_tcp(self):
        assert kiss_connection_type({CONF_KISS_HOST: "localhost"}) == KISS_CONNECTION_TCP

    def test_legacy_entry_without_host_is_none(self):
        assert kiss_connection_type({}) == KISS_CONNECTION_NONE
        assert kiss_connection_type({CONF_KISS_HOST: "  "}) == KISS_CONNECTION_NONE

    def test_explicit_type_wins_over_host(self):
        opts = {CONF_KISS_CONNECTION: KISS_CONNECTION_NONE, CONF_KISS_HOST: "localhost"}
        assert kiss_connection_type(opts) == KISS_CONNECTION_NONE
        opts[CONF_KISS_CONNECTION] = KISS_CONNECTION_SERIAL
        assert kiss_connection_type(opts) == KISS_CONNECTION_SERIAL


class TestKissConfigured:
    def test_serial_needs_port(self, hass: HomeAssistant):
        coord = _coordinator(hass, {CONF_KISS_CONNECTION: KISS_CONNECTION_SERIAL})
        assert not coord.kiss_configured

    def test_serial_with_port(self, hass: HomeAssistant):
        coord = _coordinator(hass, {
            CONF_KISS_CONNECTION: KISS_CONNECTION_SERIAL,
            CONF_KISS_SERIAL_PORT: "/dev/ttyUSB0",
        })
        assert coord.kiss_configured

    def test_serial_ignores_tcp_host(self, hass: HomeAssistant):
        coord = _coordinator(hass, {
            CONF_KISS_CONNECTION: KISS_CONNECTION_SERIAL,
            CONF_KISS_HOST: "localhost",
        })
        assert not coord.kiss_configured

    def test_none_disables(self, hass: HomeAssistant):
        coord = _coordinator(hass, {
            CONF_KISS_CONNECTION: KISS_CONNECTION_NONE,
            CONF_KISS_HOST: "localhost",
            CONF_KISS_SERIAL_PORT: "/dev/ttyUSB0",
        })
        assert not coord.kiss_configured


# ---------------------------------------------------------------------------
# Serial transport, end to end through serialx
# ---------------------------------------------------------------------------

async def test_serial_transport_rx_and_tx(hass: HomeAssistant, socket_enabled):
    """Run the serial path through real serialx, using a socket:// port URL.

    socket:// is serialx's raw serial-over-TCP backend (a serial device server).
    It takes the same code path as a local port or an ESPHome serial proxy:
    open_serial_connection(url=..., baudrate=...) and stream reader/writer.
    """
    received = bytearray()
    got_tx = asyncio.Event()
    inbound = encode_kiss_frame(
        encode_ax25_ui("W1ABC-9", "APRS", ["WIDE1-1"], b"!4903.50N/07201.75W>mobile")
    )

    async def _tnc(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(inbound)
        await writer.drain()
        while data := await reader.read(1024):
            received.extend(data)
            if received.count(0xC0) >= 2:
                got_tx.set()
        writer.close()

    server = await asyncio.start_server(_tnc, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    coord = _coordinator(hass, {
        CONF_HOST: "",  # no APRS-IS
        CONF_KISS_CONNECTION: KISS_CONNECTION_SERIAL,
        CONF_KISS_SERIAL_PORT: f"socket://127.0.0.1:{port}",
        CONF_KISS_BAUDRATE: 9600,
        CONF_STATIONS: [{"callsign": "W1ABC-9", "position_type": "none"}],
    })
    await coord.async_start()
    try:
        async with asyncio.timeout(5):
            while coord.kiss_rx_packets == 0:
                await asyncio.sleep(0.01)
        assert coord.kiss_connected
        assert coord.kiss_rx_packets == 1

        await coord._kiss_write_packet("KE5YIM>APRS:>hello from serial")
        async with asyncio.timeout(5):
            await got_tx.wait()
        expected = encode_kiss_frame(
            encode_ax25_ui("KE5YIM", APRS_TOCALL, ["WIDE1-1", "WIDE2-1"], b">hello from serial")
        )
        assert bytes(received) == expected
    finally:
        await coord.async_stop()
        server.close()
        await server.wait_closed()
    assert not coord.kiss_connected


# ---------------------------------------------------------------------------
# Options flow
# ---------------------------------------------------------------------------

async def _open_kiss_step(hass: HomeAssistant, entry):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "kiss_tnc"}
    )


async def test_options_flow_serial(hass, no_io):
    entry = await _setup_entry(hass)
    result = await _open_kiss_step(hass, entry)
    assert result["step_id"] == "kiss_tnc"
    # The fixture entry has a KISS host but no explicit type: shown as TCP
    schema = result["data_schema"].schema
    default = next(k.default() for k in schema if k == CONF_KISS_CONNECTION)
    assert default == KISS_CONNECTION_TCP

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_KISS_CONNECTION: KISS_CONNECTION_SERIAL}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "kiss_tnc_serial"

    url = "esphome-hass://esphome/01ABC?port_name=TNC"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_KISS_SERIAL_PORT: url, CONF_KISS_BAUDRATE: "1200"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_KISS_CONNECTION] == KISS_CONNECTION_SERIAL
    assert entry.options[CONF_KISS_SERIAL_PORT] == url
    assert entry.options[CONF_KISS_BAUDRATE] == 1200
    assert entry.runtime_data.kiss_configured


async def test_options_flow_tcp_drops_serial_port(hass, no_io):
    entry = await _setup_entry(hass)
    hass.config_entries.async_update_entry(entry, options={
        **entry.options,
        CONF_KISS_CONNECTION: KISS_CONNECTION_SERIAL,
        CONF_KISS_SERIAL_PORT: "/dev/ttyUSB0",
    })
    await hass.async_block_till_done()

    result = await _open_kiss_step(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_KISS_CONNECTION: KISS_CONNECTION_TCP}
    )
    assert result["step_id"] == "kiss_tnc_tcp"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_KISS_HOST: " direwolf.local ", CONF_KISS_PORT: 8002}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_KISS_CONNECTION] == KISS_CONNECTION_TCP
    assert entry.options[CONF_KISS_HOST] == "direwolf.local"
    assert entry.options[CONF_KISS_PORT] == 8002
    assert CONF_KISS_SERIAL_PORT not in entry.options


async def test_options_flow_none_disables(hass, no_io):
    entry = await _setup_entry(hass)
    result = await _open_kiss_step(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_KISS_CONNECTION: KISS_CONNECTION_NONE}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert not entry.runtime_data.kiss_configured


@pytest.mark.parametrize(
    ("options", "model"),
    [
        ({CONF_KISS_HOST: "127.0.0.1"}, "TCP KISS"),
        ({CONF_KISS_CONNECTION: KISS_CONNECTION_SERIAL, CONF_KISS_SERIAL_PORT: "/dev/ttyUSB0"},
         "Serial KISS"),
    ],
)
async def test_kiss_device_model(hass, no_io, options, model):
    entry = await _setup_entry(hass)
    hass.config_entries.async_update_entry(entry, options={
        **{k: v for k, v in entry.options.items() if k != CONF_KISS_HOST}, **options,
    })
    await hass.async_block_till_done()
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    kiss = [d for d in devices if (DOMAIN, f"{entry.entry_id}_kiss_tnc") in d.identifiers]
    assert len(kiss) == 1
    assert kiss[0].model == model


async def test_options_flow_serial_rejects_bad_baudrate(hass, no_io):
    entry = await _setup_entry(hass)
    result = await _open_kiss_step(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_KISS_CONNECTION: KISS_CONNECTION_SERIAL}
    )
    for bad in ("96OO", "0", "-1200"):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_KISS_SERIAL_PORT: "/dev/ttyUSB0", CONF_KISS_BAUDRATE: bad}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {CONF_KISS_BAUDRATE: "invalid_baudrate"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_KISS_SERIAL_PORT: "/dev/ttyUSB0", CONF_KISS_BAUDRATE: " 4800 "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_KISS_BAUDRATE] == 4800


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("/dev/serial/by-id/usb-TNC-if00", "/dev/serial/by-id/usb-TNC-if00"),
        ("socket://192.168.1.10:4001", "socket://192.168.1.10:4001"),
        ("esphome-hass://esphome/01ABC?port_name=TNC", "esphome-hass://esphome/01ABC"),
        ("esphome://10.0.0.5:6053/?port_name=TNC&key=c2VjcmV0", "esphome://10.0.0.5:6053/"),
        ("rfc2217://user:pw@host:4001/x#frag", "rfc2217://host:4001/x"),
    ],
)
def test_redact_port_url(url, expected):
    assert redact_port_url(url) == expected


# ---------------------------------------------------------------------------
# Unreachable / recovered logging
# ---------------------------------------------------------------------------

async def test_unreachable_logged_once_then_recovery(hass: HomeAssistant, caplog):
    coord = _coordinator(hass, {
        CONF_HOST: "",
        CONF_KISS_CONNECTION: KISS_CONNECTION_SERIAL,
        CONF_KISS_SERIAL_PORT: "esphome-hass://esphome/01ABC?port_name=TNC",
        CONF_KISS_BAUDRATE: 1200,
    })
    caplog.set_level("DEBUG", logger="custom_components.aprs_is.coordinator")

    for _ in range(3):
        coord._log_kiss_unreachable(ConnectionRefusedError("refused"))
    coord._log_kiss_unreachable(TimeoutError())  # no message: falls back to the type name

    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert "KISS TNC unreachable at serial port esphome-hass://esphome/01ABC @" in warnings[0].getMessage()
    assert "port_name" not in warnings[0].getMessage()
    assert "@ 1200 baud: refused" in warnings[0].getMessage()
    assert any("still unreachable" in r.getMessage() and "TimeoutError" in r.getMessage()
               for r in caplog.records if r.levelname == "DEBUG")

    # Connects (recovery is logged once), then the TNC closes the connection
    reader = asyncio.StreamReader()
    reader.feed_eof()

    async def _open():
        coord._kiss_reader, coord._kiss_writer = reader, None

    caplog.clear()
    with patch.object(coord, "_kiss_open", _open), pytest.raises(
        ConnectionError, match="closed by the TNC"
    ):
        await coord._kiss_connect_and_listen()
    infos = [r.getMessage() for r in caplog.records if r.levelname == "INFO"]
    assert any("KISS TNC is reachable again at serial port" in m for m in infos)
    assert not coord._kiss_unreachable_logged

    # The close counts as a new outage: warned once again
    caplog.clear()
    coord._log_kiss_unreachable(ConnectionError("connection closed by the TNC"))
    assert [r.levelname for r in caplog.records if r.levelname == "WARNING"] == ["WARNING"]


async def test_first_connect_logs_connected(hass: HomeAssistant, caplog):
    coord = _coordinator(hass, {CONF_HOST: "", CONF_KISS_HOST: "direwolf.local", CONF_KISS_PORT: 8001})
    caplog.set_level("INFO", logger="custom_components.aprs_is.coordinator")
    reader = asyncio.StreamReader()
    reader.feed_eof()

    async def _open():
        coord._kiss_reader, coord._kiss_writer = reader, None

    with patch.object(coord, "_kiss_open", _open), pytest.raises(ConnectionError):
        await coord._kiss_connect_and_listen()
    assert "KISS TNC: connected to direwolf.local:8001" in caplog.text
    assert "reachable again" not in caplog.text
