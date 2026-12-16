"""The APRS-IS login line reports the integration version from manifest.json.

Runs the real coordinator against a fake APRS-IS server on a local TCP port.
"""
import asyncio
import json
import logging
from pathlib import Path

from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.aprs_is.const import (
    APRS_SOFTWARE_NAME,
    CONF_CALLSIGN,
    CONF_HOST,
    CONF_PASSCODE,
    CONF_PORT,
    DOMAIN,
)

_MANIFEST = Path(__file__).parent.parent / "custom_components" / DOMAIN / "manifest.json"


async def test_login_line_uses_manifest_version(
    hass: HomeAssistant, socket_enabled, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    login = asyncio.get_running_loop().create_future()

    async def server(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            writer.write(b"# fake aprsc\r\n")
            await writer.drain()
            line = await reader.readline()
            if not login.done():
                login.set_result(line.decode().strip())
            writer.write(b"# logresp KE5YIM verified, server FAKE\r\n")
            await writer.drain()
            await reader.read()  # hold the connection open until the test ends
        except ConnectionError:
            pass  # the coordinator drops the connection on unload
        finally:
            writer.close()

    srv = await asyncio.start_server(server, "127.0.0.1", 0)
    try:
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id="KE5YIM",
            title="KE5YIM",
            data={CONF_CALLSIGN: "KE5YIM", CONF_PASSCODE: 12345},
            options={CONF_HOST: "127.0.0.1", CONF_PORT: srv.sockets[0].getsockname()[1]},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)

        async with asyncio.timeout(5):
            line = await login
        version = json.loads(_MANIFEST.read_text())["version"]
        assert line.startswith(f"user KE5YIM pass 12345 vers {APRS_SOFTWARE_NAME} {version}")

        # The debug log shows the login line, but not the passcode
        assert "user KE5YIM pass ***** vers" in caplog.text
        assert "pass 12345" not in caplog.text

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    finally:
        srv.close()
        await srv.wait_closed()
