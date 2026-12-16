"""Config and options form fields: the passcode, and fields that can be cleared.

The frontend leaves a cleared optional field out of the submitted data, so these
tests clear a field by not submitting it.
"""
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import selector

from custom_components.aprs_is.const import (
    CONF_BEACON_COMMENT,
    CONF_CALLSIGN,
    CONF_HOST,
    CONF_KISS_CONNECTION,
    CONF_KISS_RF_PATH,
    CONF_PASSCODE,
    CONF_WX_BEACON_COMMENT,
    CONF_WX_BEACON_FROM_CALL,
    CONF_WX_BEACON_LATITUDE,
    CONF_WX_BEACON_LONGITUDE,
    CONF_WX_ENT_TEMP,
    CONF_WX_ENT_WIND_SPEED,
    CONF_WX_STALENESS_ENTITY,
    DOMAIN,
    KISS_CONNECTION_NONE,
)
from custom_components.aprs_is.coordinator import AprsIsCoordinator

from .test_setup import _setup_entry


@pytest.fixture(autouse=True)
def no_io():
    with (
        patch.object(AprsIsCoordinator, "async_start", AsyncMock()),
        patch.object(AprsIsCoordinator, "async_stop", AsyncMock()),
        patch.object(AprsIsCoordinator, "async_reconnect", AsyncMock()),
    ):
        yield


def _assert_passcode_hidden(result) -> None:
    key, field = next(
        (k, v) for k, v in result["data_schema"].schema.items() if k == CONF_PASSCODE
    )
    assert field.config["type"] == selector.TextSelectorType.PASSWORD
    assert not key.description
    assert "12345" not in str(result["data_schema"].schema)


async def _user_flow(hass: HomeAssistant, passcode: str):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    _assert_passcode_hidden(result)
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CALLSIGN: "KE5YIM", CONF_PASSCODE: passcode}
    )


@pytest.mark.parametrize(("entered", "stored"), [("-1", -1), ("0", 0), (" 12345 ", 12345), ("99999", 99999)])
async def test_user_flow_stores_passcode_as_int(hass, entered, stored):
    result = await _user_flow(hass, entered)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_CALLSIGN: "KE5YIM", CONF_PASSCODE: stored}
    await hass.async_block_till_done()


@pytest.mark.parametrize("entered", ["", "abc", "-2", "100000", "1.5", "1_0"])
async def test_user_flow_rejects_invalid_passcode(hass, entered):
    result = await _user_flow(hass, entered)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_PASSCODE: "invalid_passcode"}
    _assert_passcode_hidden(result)


async def test_reconfigure_blank_passcode_keeps_stored(hass):
    """Also when only the SSID changes: the passcode is the same for every SSID."""
    entry = await _setup_entry(hass)
    result = await entry.start_reconfigure_flow(hass)
    _assert_passcode_hidden(result)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CALLSIGN: "KE5YIM-5"}
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert dict(entry.data) == {CONF_CALLSIGN: "KE5YIM-5", CONF_PASSCODE: 12345}


async def test_reconfigure_new_base_callsign_needs_passcode(hass):
    entry = await _setup_entry(hass)
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CALLSIGN: "NOCALL"}
    )
    assert result["errors"] == {CONF_PASSCODE: "passcode_required"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CALLSIGN: "NOCALL", CONF_PASSCODE: "nope"}
    )
    assert result["errors"] == {CONF_PASSCODE: "invalid_passcode"}
    assert entry.data[CONF_CALLSIGN] == "KE5YIM"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CALLSIGN: "NOCALL", CONF_PASSCODE: "-1"}
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert dict(entry.data) == {CONF_CALLSIGN: "NOCALL", CONF_PASSCODE: -1}


_WX_SET = {
    CONF_WX_BEACON_FROM_CALL: "KE5YIM-13",
    CONF_WX_BEACON_LATITUDE: 33.0,
    CONF_WX_BEACON_LONGITUDE: -97.0,
    CONF_WX_ENT_TEMP: "sensor.temp",
    CONF_WX_ENT_WIND_SPEED: "sensor.wind",
    CONF_WX_STALENESS_ENTITY: "sensor.uptime",
}


@pytest.mark.parametrize(
    ("step", "before", "submit", "after"),
    [
        ("aprs_is", {CONF_HOST: "noam.aprs2.net"}, {}, {CONF_HOST: ""}),
        ("station_beacon", {CONF_BEACON_COMMENT: "hi"}, {}, {CONF_BEACON_COMMENT: ""}),
        (
            "kiss_tnc",
            {CONF_KISS_RF_PATH: "WIDE1-1"},
            {CONF_KISS_CONNECTION: KISS_CONNECTION_NONE},
            {CONF_KISS_RF_PATH: ""},
        ),
        (
            "wx_beacon",
            {**_WX_SET, CONF_WX_BEACON_COMMENT: "hi"},
            {},
            {**dict.fromkeys(_WX_SET), CONF_WX_BEACON_COMMENT: ""},
        ),
    ],
)
async def test_cleared_fields_stay_cleared(hass, step, before, submit, after):
    entry = await _setup_entry(hass)
    hass.config_entries.async_update_entry(entry, options={**entry.options, **before})
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step}
    )
    # The form still shows the saved values
    shown = {
        str(k): k.description["suggested_value"]
        for k in result["data_schema"].schema
        if k.description
    }
    assert before.items() <= shown.items()

    result = await hass.config_entries.options.async_configure(result["flow_id"], submit)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert {k: entry.options.get(k) for k in after} == after
