"""TOTP message authentication: algorithm, coordinator handling, options flow, blueprint."""
import base64
import shutil
from pathlib import Path
from unittest.mock import AsyncMock, patch

import aprslib
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_mock_service,
)

from custom_components.aprs_is import totp
from custom_components.aprs_is.const import (
    CONF_CALLSIGN,
    CONF_PASSCODE,
    CONF_TOTP_WINDOW,
    DOMAIN,
    EVENT_MESSAGE_RECEIVED,
    EVENT_PACKET_RECEIVED,
    TOTP_LOCKOUT_DURATIONS,
    TOTP_MAX_FAILURES,
    TOTP_STEP,
)
from custom_components.aprs_is.coordinator import AprsIsCoordinator, _classify_packet
from custom_components.aprs_is.totp import (
    TotpStore,
    hotp,
    matching_step,
    provisioning_uri,
    split_code,
    time_step,
)

# RFC 6238 Appendix B SHA1 seed "12345678901234567890"
_RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()
_SECRET_A = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
_SECRET_B = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
_T0 = 1_800_000_000.0  # fixed "now"
_BLUEPRINT = Path(__file__).parent.parent / "blueprints/automation/aprs_is/aprs_totp_command.yaml"


def _code(secret: str, now: float = _T0, steps_ago: int = 0) -> str:
    return hotp(secret, time_step(now) - steps_ago)


@pytest.fixture
def frozen_now():
    """Pin TOTP wall-clock time; yields a setter for moving it."""
    clock = {"now": _T0}
    with patch.object(totp, "_now", lambda: clock["now"]):
        yield clock


# ---------------------------------------------------------------------------
# Algorithm
# ---------------------------------------------------------------------------

class TestAlgorithm:
    @pytest.mark.parametrize(
        ("t", "expected"),
        [
            (59, "94287082"),
            (1111111109, "07081804"),
            (1111111111, "14050471"),
            (1234567890, "89005924"),
            (2000000000, "69279037"),
            (20000000000, "65353130"),
        ],
    )
    def test_rfc6238_vectors(self, t, expected):
        assert hotp(_RFC_SECRET, time_step(t), digits=8) == expected
        assert hotp(_RFC_SECRET, time_step(t)) == expected[-6:]

    def test_generate_secret_is_base32_160_bit(self):
        secret = totp.generate_secret()
        assert len(secret) == 32 and "=" not in secret
        assert len(base64.b32decode(secret)) == 20
        assert secret != totp.generate_secret()

    def test_secret_accepts_lowercase_and_spaces(self):
        assert hotp("jbsw y3dp ehpk 3pxp jbsw y3dp ehpk 3pxp", 1) == hotp(_SECRET_A, 1)

    @pytest.mark.parametrize(
        ("steps_ago", "accepted"),
        [(-2, False), (-1, True), (0, True), (3, True), (6, True), (7, False)],
    )
    def test_window_default_3_minutes(self, steps_ago, accepted):
        code = _code(_SECRET_A, steps_ago=steps_ago)
        step = matching_step(_SECRET_A, code, _T0)
        if accepted:
            assert step == time_step(_T0) - steps_ago
        else:
            assert step is None

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("porch light on 123456", ("porch light on", "123456")),
            ("  porch   light on   123456  ", ("porch   light on", "123456")),
            ("123456", ("", "123456")),
            ("porch light on", ("porch light on", None)),
            ("porch light on 12345", ("porch light on 12345", None)),
            ("porch light on 1234567", ("porch light on 1234567", None)),
            ("123456 porch light on", ("123456 porch light on", None)),
            ("porch light on12345a", ("porch light on12345a", None)),
            ("", ("", None)),
        ],
    )
    def test_split_code(self, text, expected):
        assert split_code(text) == expected

    def test_provisioning_uri(self):
        uri = provisioning_uri(_SECRET_A, "KE5YIM")
        assert uri.startswith("otpauth://totp/APRS-IS%20HA%3AKE5YIM?")
        assert f"secret={_SECRET_A}" in uri
        assert "issuer=APRS-IS%20HA" in uri
        assert "digits=6" in uri and f"period={TOTP_STEP}" in uri


# ---------------------------------------------------------------------------
# Coordinator handling
# ---------------------------------------------------------------------------

async def _coordinator(hass: HomeAssistant, users: dict[str, str]) -> AprsIsCoordinator:
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_CALLSIGN: "KE5YIM", CONF_PASSCODE: "12345"}
    )
    entry.add_to_hass(hass)
    coord = AprsIsCoordinator(hass, entry)
    coord._send_ack = AsyncMock()
    await coord.totp.async_load()
    for call, secret in users.items():
        await coord.totp.async_add(call, secret)
    return coord


async def _receive(coord: AprsIsCoordinator, sender: str, text: str, msgid: str | None = "1"):
    line = f"{sender}>APRS,TCPIP*::KE5YIM   :{text}" + (f"{{{msgid}" if msgid else "")
    packet = aprslib.parse(line)
    packet["raw"] = line
    packet["_type"] = _classify_packet(packet)
    await coord._process_packet(packet, line)


@pytest.fixture
def events(hass: HomeAssistant):
    return async_capture_events(hass, EVENT_MESSAGE_RECEIVED)


def _last(events) -> dict:
    return events[-1].data


class TestCoordinator:
    async def test_command_normalized(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        await _receive(coord, "KE5YIM-7", f"  Porch   LIGHT On  {_code(_SECRET_A)}")
        assert _last(events)["command"] == "Porch   LIGHT On"
        assert _last(events)["command_normalized"] == "porch light on"

    async def test_event_data_trigger_on_normalized_command(self, hass, frozen_now, tmp_path):
        hass.config.config_dir = str(tmp_path)  # HA writes its default blueprints here
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        lights = async_mock_service(hass, "light", "turn_on")
        assert await async_setup_component(
            hass,
            "automation",
            {
                "automation": {
                    "triggers": [{
                        "trigger": "event",
                        "event_type": EVENT_MESSAGE_RECEIVED,
                        "event_data": {"totp_valid": True, "command_normalized": "porch light on"},
                    }],
                    "actions": [{"action": "light.turn_on", "target": {"entity_id": "light.porch"}}],
                }
            },
        )
        await _receive(coord, "KE5YIM-7", f"PORCH Light on {_code(_SECRET_A)}", "1")
        await _receive(coord, "KE5YIM-7", f"PORCH Light on {_code(_SECRET_A)}", "1")  # radio retry
        await hass.async_block_till_done()
        assert len(lights) == 1

    async def test_valid_then_same_code_replayed(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        code = _code(_SECRET_A)

        await _receive(coord, "KE5YIM-7", f"porch light on {code}", "1")
        data = _last(events)
        assert data["totp_valid"] is True
        assert data["totp_status"] == "valid"
        assert data["command"] == "porch light on"
        assert data["base_callsign"] == "KE5YIM"
        assert data["duplicate"] is False
        assert data["parsed"]["message_text"] == f"porch light on {code}"

        await _receive(coord, "KE5YIM-7", f"porch light on {code}", "2")
        assert _last(events)["totp_status"] == "replayed"
        assert _last(events)["totp_valid"] is False

    async def test_older_code_after_newer_is_replayed(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        await _receive(coord, "KE5YIM-7", f"a {_code(_SECRET_A, steps_ago=1)}", "1")
        assert _last(events)["totp_status"] == "valid"
        await _receive(coord, "KE5YIM-7", f"b {_code(_SECRET_A, steps_ago=3)}", "2")
        assert _last(events)["totp_status"] == "replayed"

    async def test_newer_code_accepted(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        await _receive(coord, "KE5YIM-7", f"a {_code(_SECRET_A)}", "1")
        frozen_now["now"] += TOTP_STEP
        await _receive(coord, "KE5YIM-7", f"b {_code(_SECRET_A, frozen_now['now'])}", "2")
        assert _last(events)["totp_status"] == "valid"

    async def test_any_ssid_shares_base_secret(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        await _receive(coord, "KE5YIM", f"x {_code(_SECRET_A)}")
        assert _last(events)["totp_status"] == "valid"
        assert _last(events)["base_callsign"] == "KE5YIM"

    async def test_not_configured_keeps_text(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        await _receive(coord, "NOCALL-7", "call me 123456")
        data = _last(events)
        assert data["totp_status"] == "not_configured"
        assert data["totp_valid"] is False
        assert data["command"] == "call me 123456"

    async def test_missing_code(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        await _receive(coord, "KE5YIM-7", "porch light on")
        assert _last(events)["totp_status"] == "missing"
        assert _last(events)["command"] == "porch light on"

    async def test_wrong_code_invalid(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        await _receive(coord, "KE5YIM-7", f"x {_code(_SECRET_B)}")
        assert _last(events)["totp_status"] == "invalid"
        assert _last(events)["command"] == "x"

    async def test_lockout_after_failures_and_expiry(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        for i in range(TOTP_MAX_FAILURES):
            await _receive(coord, "KE5YIM-7", "x 000000" if _code(_SECRET_A) != "000000" else "x 111111", str(i))
            assert _last(events)["totp_status"] == "invalid"

        await _receive(coord, "KE5YIM-7", f"x {_code(_SECRET_A)}", "99")
        assert _last(events)["totp_status"] == "locked_out"
        assert _last(events)["totp_valid"] is False

        frozen_now["now"] += TOTP_LOCKOUT_DURATIONS[0] + 1
        await _receive(coord, "KE5YIM-7", f"x {_code(_SECRET_A, frozen_now['now'])}", "100")
        assert _last(events)["totp_status"] == "valid"

    async def test_users_are_independent(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A, "NOCALL": _SECRET_B})
        await _receive(coord, "KE5YIM-7", f"x {_code(_SECRET_A)}", "1")
        assert _last(events)["totp_status"] == "valid"
        await _receive(coord, "NOCALL-9", f"x {_code(_SECRET_B)}", "1")
        assert _last(events)["totp_status"] == "valid"
        assert _last(events)["base_callsign"] == "NOCALL"

        # Lock NOCALL out; KE5YIM is unaffected.
        for i in range(TOTP_MAX_FAILURES):
            await _receive(coord, "NOCALL-9", "x 999999" if _code(_SECRET_B) != "999999" else "x 888888", f"f{i}")
        await _receive(coord, "NOCALL-9", f"x {_code(_SECRET_B)}", "z")
        assert _last(events)["totp_status"] == "locked_out"
        frozen_now["now"] += TOTP_STEP
        await _receive(coord, "KE5YIM-7", f"x {_code(_SECRET_A, frozen_now['now'])}", "2")
        assert _last(events)["totp_status"] == "valid"

    async def test_radio_retry_is_duplicate_and_still_acked(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        code = _code(_SECRET_A)
        await _receive(coord, "KE5YIM-7", f"x {code}", "7")
        await _receive(coord, "KE5YIM-7", f"x {code}", "7")
        data = _last(events)
        assert data["totp_status"] == "duplicate"
        assert data["duplicate"] is True
        assert data["totp_valid"] is False
        assert data["command"] == "x"
        assert coord._send_ack.await_count == 2

    async def test_retried_typo_does_not_count_toward_lockout(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        bad = "x 000000" if _code(_SECRET_A) != "000000" else "x 111111"
        await _receive(coord, "KE5YIM-7", bad, "5")
        for _ in range(TOTP_MAX_FAILURES * 2):
            await _receive(coord, "KE5YIM-7", bad, "5")
        assert _last(events)["totp_status"] == "duplicate"
        await _receive(coord, "KE5YIM-7", f"x {_code(_SECRET_A)}", "6")
        assert _last(events)["totp_status"] == "valid"

    async def test_fields_on_packet_received_too(self, hass, frozen_now):
        packet_events = async_capture_events(hass, EVENT_PACKET_RECEIVED)
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        await _receive(coord, "KE5YIM-7", f"x {_code(_SECRET_A)}")
        assert packet_events[-1].data["totp_valid"] is True

    async def test_no_fields_on_non_message_packets(self, hass, frozen_now):
        packet_events = async_capture_events(hass, EVENT_PACKET_RECEIVED)
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        line = "KE5YIM-7>APRS,TCPIP*:!4903.50N/07201.75W>mobile"
        packet = aprslib.parse(line)
        packet["_type"] = _classify_packet(packet)
        await coord._process_packet(packet, line)
        assert "totp_valid" not in packet_events[-1].data

    async def test_notification_shows_command_and_verdict(self, hass, frozen_now):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        with patch(
            "custom_components.aprs_is.coordinator.persistent_notification.async_create"
        ) as create:
            await _receive(coord, "KE5YIM-7", f"porch light on {_code(_SECRET_A)}")
        message = create.call_args.kwargs["message"]
        assert "porch light on" in message
        assert "**TOTP:** verified" in message
        assert _code(_SECRET_A) not in message


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

class TestPersistence:
    async def test_state_survives_restart(self, hass, hass_storage, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A, "NOCALL": _SECRET_B})
        code = _code(_SECRET_A)
        await _receive(coord, "KE5YIM-7", f"x {code}", "1")
        for i in range(TOTP_MAX_FAILURES):
            await _receive(coord, "NOCALL-9", "x 999999" if _code(_SECRET_B) != "999999" else "x 888888", f"f{i}")
        await coord.totp.async_flush()

        key = f"{DOMAIN}.{coord.entry.entry_id}.totp"
        stored = hass_storage[key]["data"]["users"]
        assert stored["KE5YIM"]["secret"] == _SECRET_A
        assert stored["KE5YIM"]["last_step"] == time_step(_T0)
        assert stored["NOCALL"]["locked_until"] > _T0
        assert "totp" not in coord.entry.options

        # A new coordinator (as after an HA restart) for the same entry.
        coord2 = AprsIsCoordinator(hass, coord.entry)
        coord2._send_ack = AsyncMock()
        await coord2.totp.async_load()
        assert coord2.totp.callsigns() == ["KE5YIM", "NOCALL"]
        await _receive(coord2, "KE5YIM-7", f"x {code}", "2")
        assert _last(events)["totp_status"] == "replayed"
        await _receive(coord2, "NOCALL-9", f"x {_code(_SECRET_B)}", "3")
        assert _last(events)["totp_status"] == "locked_out"

    async def test_store_is_private(self, hass):
        with patch.object(totp, "Store") as store_cls:
            TotpStore(hass, "abc")
        args, kwargs = store_cls.call_args
        assert args[2] == f"{DOMAIN}.abc.totp"
        assert kwargs["private"] is True
        assert kwargs["atomic_writes"] is True

    async def test_remove_entry_deletes_store(self, hass, hass_storage):
        store = TotpStore(hass, "abc")
        await store.async_add("KE5YIM", _SECRET_A)
        assert f"{DOMAIN}.abc.totp" in hass_storage
        await store.async_remove_store()
        assert f"{DOMAIN}.abc.totp" not in hass_storage


# ---------------------------------------------------------------------------
# Options flow
# ---------------------------------------------------------------------------

@pytest.fixture
def no_io():
    """Stub out coordinator I/O (see test_kiss_serial.no_io for why not `mock_network`)."""
    with (
        patch.object(AprsIsCoordinator, "async_start", AsyncMock()),
        patch.object(AprsIsCoordinator, "async_stop", AsyncMock()),
        patch.object(AprsIsCoordinator, "async_reconnect", AsyncMock()),
    ):
        yield


async def _setup_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="KE5YIM",
        title="KE5YIM",
        data={CONF_CALLSIGN: "KE5YIM", CONF_PASSCODE: 12345},
        options={"host": "rotate.aprs.net", "port": 14580},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _open_totp_menu(hass, entry, step: str):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "totp"}
    )
    assert result["type"] is FlowResultType.MENU
    if step == "menu":
        return result
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def _enroll(hass, entry, callsign: str) -> str:
    result = await _open_totp_menu(hass, entry, "add_totp")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_CALLSIGN: callsign}
    )
    assert result["step_id"] == "totp_confirm"
    secret = result["description_placeholders"]["secret"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"code": hotp(secret, time_step(totp._now()))}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    return secret


class TestOptionsFlow:
    async def test_enroll_two_users_and_remove(self, hass, hass_storage, no_io):
        entry = await _setup_entry(hass)
        options_before = dict(entry.options)
        reload_listener = AsyncMock()
        entry.async_on_unload(entry.add_update_listener(reload_listener))

        result = await _open_totp_menu(hass, entry, "menu")
        assert result["menu_options"] == ["add_totp", "totp_settings"]

        # Wrong code first: error, nothing stored.
        result = await _open_totp_menu(hass, entry, "add_totp")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_CALLSIGN: "ke5yim-7"}
        )
        assert result["step_id"] == "totp_confirm"
        assert result["description_placeholders"]["callsign"] == "KE5YIM"
        secret = result["description_placeholders"]["secret"]
        qr_key = next(k for k in result["data_schema"].schema if k == "qr_code")
        qr = result["data_schema"].schema[qr_key].config["data"]
        assert qr == provisioning_uri(secret, "KE5YIM")
        wrong = "000000" if hotp(secret, time_step(totp._now())) != "000000" else "111111"
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"code": wrong}
        )
        assert result["errors"] == {"code": "invalid_code"}
        assert entry.runtime_data.totp.callsigns() == []

        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"code": hotp(secret, time_step(totp._now()))}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await _enroll(hass, entry, "NOCALL")
        await hass.async_block_till_done()

        store = entry.runtime_data.totp
        assert store.callsigns() == ["KE5YIM", "NOCALL"]
        assert dict(entry.options) == options_before
        reload_listener.assert_not_called()
        assert secret not in str(hass_storage.get("core.config_entries", ""))

        # Duplicate add (other SSID, same base).
        result = await _open_totp_menu(hass, entry, "add_totp")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_CALLSIGN: "KE5YIM-9"}
        )
        assert result["errors"] == {CONF_CALLSIGN: "already_configured"}

        result = await _open_totp_menu(hass, entry, "menu")
        assert result["menu_options"] == ["add_totp", "remove_totp", "totp_settings"]
        assert result["description_placeholders"]["users"] == "KE5YIM, NOCALL"

        result = await _open_totp_menu(hass, entry, "remove_totp")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_CALLSIGN: "NOCALL"}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert store.callsigns() == ["KE5YIM"]

    async def test_invalid_callsign(self, hass, no_io):
        entry = await _setup_entry(hass)
        result = await _open_totp_menu(hass, entry, "add_totp")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_CALLSIGN: "not a call"}
        )
        assert result["errors"] == {CONF_CALLSIGN: "invalid_callsign"}

    async def test_aborts_when_not_loaded(self, hass):
        entry = MockConfigEntry(
            domain=DOMAIN, data={CONF_CALLSIGN: "KE5YIM", CONF_PASSCODE: 12345}
        )
        entry.add_to_hass(hass)
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "totp"}
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "not_loaded"


# ---------------------------------------------------------------------------
# Blueprint
# ---------------------------------------------------------------------------

class TestBlueprint:
    async def _automation(self, hass, tmp_path, allowed: list[str]):
        dest = tmp_path / "blueprints/automation/aprs_is"
        dest.mkdir(parents=True)
        shutil.copy(_BLUEPRINT, dest / _BLUEPRINT.name)
        hass.config.config_dir = str(tmp_path)
        lights = async_mock_service(hass, "light", "turn_on")
        replies = async_mock_service(hass, DOMAIN, "send_message")
        assert await async_setup_component(
            hass,
            "automation",
            {
                "automation": {
                    "use_blueprint": {
                        "path": f"aprs_is/{_BLUEPRINT.name}",
                        "input": {
                            "command": "Porch Light On",
                            "allowed_callsigns": allowed,
                            "command_actions": [
                                {"action": "light.turn_on", "target": {"entity_id": "light.porch"}}
                            ],
                        },
                    }
                }
            },
        )
        await hass.async_block_till_done()
        return lights, replies

    @staticmethod
    def _fire(hass, **data):
        base = {
            "from": "KE5YIM-7", "base_callsign": "KE5YIM", "command": "porch light on",
            "command_normalized": "porch light on",
            "totp_valid": True, "totp_status": "valid", "duplicate": False,
        }
        hass.bus.async_fire(EVENT_MESSAGE_RECEIVED, {**base, **data})

    async def test_runs_once_for_valid_command(self, hass, tmp_path):
        lights, replies = await self._automation(hass, tmp_path, [])
        self._fire(hass)
        self._fire(hass, totp_valid=False, totp_status="duplicate", duplicate=True)
        self._fire(hass, totp_valid=False, totp_status="replayed")
        self._fire(hass, command="porch light off", command_normalized="porch light off")
        await hass.async_block_till_done()
        assert len(lights) == 1
        assert len(replies) == 1
        assert replies[0].data == {"to": "KE5YIM-7", "message": "OK: porch light on"}

    async def test_allowed_callsigns(self, hass, tmp_path):
        lights, _ = await self._automation(hass, tmp_path, ["ke5yim"])
        self._fire(hass, **{"from": "NOCALL-9", "base_callsign": "NOCALL"})
        await hass.async_block_till_done()
        assert len(lights) == 0
        self._fire(hass)
        await hass.async_block_till_done()
        assert len(lights) == 1


class TestFlush:
    async def test_flush_writes_only_pending_state(self, hass, hass_storage, frozen_now):
        store = TotpStore(hass, "abc")
        await store.async_flush()
        assert f"{DOMAIN}.abc.totp" not in hass_storage

        await store.async_add("KE5YIM", _SECRET_A)
        hass_storage.pop(f"{DOMAIN}.abc.totp")
        await store.async_flush()
        assert f"{DOMAIN}.abc.totp" not in hass_storage

        assert store.verify("KE5YIM-7", _code(_SECRET_A)).status == "valid"
        await store.async_flush()
        users = hass_storage[f"{DOMAIN}.abc.totp"]["data"]["users"]
        assert users["KE5YIM"]["last_step"] == time_step(_T0)

    async def test_reload_reads_fresh_state(self, hass, frozen_now):
        """Unload flushes, so a new store right after sees the used code."""
        store = TotpStore(hass, "abc")
        await store.async_add("KE5YIM", _SECRET_A)
        code = _code(_SECRET_A)
        assert store.verify("KE5YIM", code).status == "valid"
        await store.async_flush()
        again = TotpStore(hass, "abc")
        await again.async_load()
        assert again.verify("KE5YIM", code).status == "replayed"


# ---------------------------------------------------------------------------
# Hardening: dedup by text, escalating lockouts, notifications, window option
# ---------------------------------------------------------------------------

def _bad(secret: str, now: float = _T0) -> str:
    """A code that doesn't match anywhere in a 10-minute window."""
    valid = {hotp(secret, time_step(now) - i) for i in range(-1, 21)}
    return next(c for c in ("000000", "111111", "222222", "333333") if c not in valid)


async def _lock_out(coord, sender: str, secret: str, now: float, tag: str):
    for i in range(TOTP_MAX_FAILURES):
        await _receive(coord, sender, f"x {_bad(secret, now)}", f"{tag}{i}")


class TestDedupByText:
    async def test_spoofed_msgid_cannot_block_real_message(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        # Attacker guesses the radio's next msgid and sends junk first.
        await _receive(coord, "KE5YIM-7", "junk", "42")
        assert _last(events)["totp_status"] == "missing"
        await _receive(coord, "KE5YIM-7", f"porch light on {_code(_SECRET_A)}", "42")
        assert _last(events)["totp_status"] == "valid"
        assert _last(events)["duplicate"] is False

    async def test_identical_retry_still_duplicate(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        text = f"porch light on {_code(_SECRET_A)}"
        await _receive(coord, "KE5YIM-7", text, "42")
        await _receive(coord, "KE5YIM-7", text, "42")
        assert _last(events)["totp_status"] == "duplicate"

    async def test_copy_without_msgid_is_duplicate_not_replay(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        text = f"porch light on {_code(_SECRET_A)}"
        await _receive(coord, "KE5YIM-7", text, None)
        assert _last(events)["totp_status"] == "valid"
        await _receive(coord, "KE5YIM-7", text, None)  # same packet via the other transport
        assert _last(events)["totp_status"] == "duplicate"

    async def test_unenrolled_message_without_msgid_not_deduped(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        await _receive(coord, "NOCALL", "hello", None)
        await _receive(coord, "NOCALL", "hello", None)
        assert _last(events)["duplicate"] is False

    def test_dedup_key_includes_text(self, hass):
        coord = AprsIsCoordinator(hass, MockConfigEntry(domain=DOMAIN, data={CONF_CALLSIGN: "KE5YIM", CONF_PASSCODE: "1"}))
        assert coord._is_duplicate_message("KE5YIM", "NOCALL", "1", "a") is False
        assert coord._is_duplicate_message("KE5YIM", "NOCALL", "1", "b") is False
        assert coord._is_duplicate_message("KE5YIM", "NOCALL", "1", "a") is True


class TestEscalatingLockout:
    async def test_durations_escalate_and_cap(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        expected = list(TOTP_LOCKOUT_DURATIONS) + [TOTP_LOCKOUT_DURATIONS[-1]]
        for n, duration in enumerate(expected):
            await _lock_out(coord, "KE5YIM-7", _SECRET_A, frozen_now["now"], f"r{n}")
            await _receive(coord, "KE5YIM-7", f"x {_code(_SECRET_A, frozen_now['now'])}", f"p{n}")
            assert _last(events)["totp_status"] == "locked_out"
            frozen_now["now"] += duration - 1
            await _receive(coord, "KE5YIM-7", f"x {_code(_SECRET_A, frozen_now['now'])}", f"l{n}")
            assert _last(events)["totp_status"] == "locked_out", n
            frozen_now["now"] += 2

    async def test_valid_code_resets_escalation(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        await _lock_out(coord, "KE5YIM-7", _SECRET_A, frozen_now["now"], "a")
        frozen_now["now"] += TOTP_LOCKOUT_DURATIONS[0] + 1
        await _receive(coord, "KE5YIM-7", f"x {_code(_SECRET_A, frozen_now['now'])}", "ok")
        assert _last(events)["totp_status"] == "valid"

        await _lock_out(coord, "KE5YIM-7", _SECRET_A, frozen_now["now"], "b")
        frozen_now["now"] += TOTP_LOCKOUT_DURATIONS[0] + 1
        frozen_now["now"] += TOTP_STEP
        await _receive(coord, "KE5YIM-7", f"x {_code(_SECRET_A, frozen_now['now'])}", "ok2")
        assert _last(events)["totp_status"] == "valid"  # back to 15 min, not 1 h

    async def test_escalation_survives_restart(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        await _lock_out(coord, "KE5YIM-7", _SECRET_A, frozen_now["now"], "a")
        frozen_now["now"] += TOTP_LOCKOUT_DURATIONS[0] + 1
        await coord.totp.async_flush()

        coord2 = AprsIsCoordinator(hass, coord.entry)
        coord2._send_ack = AsyncMock()
        await coord2.totp.async_load()
        await _lock_out(coord2, "KE5YIM-7", _SECRET_A, frozen_now["now"], "b")
        frozen_now["now"] += TOTP_LOCKOUT_DURATIONS[0] + 1
        await _receive(coord2, "KE5YIM-7", f"x {_code(_SECRET_A, frozen_now['now'])}", "c")
        assert _last(events)["totp_status"] == "locked_out"  # second lockout is 1 h


class TestSecurityNotifications:
    @staticmethod
    def _security_calls(create, base="KE5YIM"):
        return [
            c.kwargs for c in create.call_args_list
            if c.kwargs.get("notification_id") == f"{DOMAIN}_totp_security_{base}"
        ]

    async def test_lockout_notifies_once(self, hass, frozen_now):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        with patch(
            "custom_components.aprs_is.coordinator.persistent_notification.async_create"
        ) as create:
            await _lock_out(coord, "KE5YIM-7", _SECRET_A, _T0, "a")
            await _receive(coord, "KE5YIM-7", f"x {_code(_SECRET_A)}", "b")  # while locked
        calls = self._security_calls(create)
        assert len(calls) == 1
        assert "locked out for 15 minutes" in calls[0]["message"]
        assert calls[0]["title"] == "APRS TOTP warning — KE5YIM"

    async def test_replay_notifies(self, hass, frozen_now):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        code = _code(_SECRET_A)
        with patch(
            "custom_components.aprs_is.coordinator.persistent_notification.async_create"
        ) as create:
            await _receive(coord, "KE5YIM-7", f"garage open {code}", "1")
            assert self._security_calls(create) == []
            await _receive(coord, "KE5YIM-7", f"porch light on {code}", "2")
        calls = self._security_calls(create)
        assert len(calls) == 1
        assert "already used" in calls[0]["message"]
        assert "porch light on" in calls[0]["message"]
        assert code not in calls[0]["message"]

    async def test_duplicates_and_invalid_do_not_notify(self, hass, frozen_now):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        text = f"x {_code(_SECRET_A)}"
        with patch(
            "custom_components.aprs_is.coordinator.persistent_notification.async_create"
        ) as create:
            await _receive(coord, "KE5YIM-7", text, "1")
            await _receive(coord, "KE5YIM-7", text, "1")
            await _receive(coord, "KE5YIM-7", f"x {_bad(_SECRET_A)}", "2")
        assert self._security_calls(create) == []

    def test_format_duration(self):
        from custom_components.aprs_is.coordinator import _format_duration

        assert _format_duration(900) == "15 minutes"
        assert _format_duration(3600) == "1 hour"
        assert _format_duration(14400) == "4 hours"
        assert _format_duration(86400) == "24 hours"


class TestWindowOption:
    async def _coord_with_window(self, hass, minutes):
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={CONF_CALLSIGN: "KE5YIM", CONF_PASSCODE: "12345"},
            options={CONF_TOTP_WINDOW: minutes},
        )
        entry.add_to_hass(hass)
        coord = AprsIsCoordinator(hass, entry)
        coord._send_ack = AsyncMock()
        await coord.totp.async_add("KE5YIM", _SECRET_A)
        return coord

    async def test_default_is_3_minutes(self, hass, frozen_now, events):
        coord = await _coordinator(hass, {"KE5YIM": _SECRET_A})
        await _receive(coord, "KE5YIM-7", f"x {_code(_SECRET_A, steps_ago=7)}", "1")
        assert _last(events)["totp_status"] == "invalid"
        await _receive(coord, "KE5YIM-7", f"x {_code(_SECRET_A, steps_ago=6)}", "2")
        assert _last(events)["totp_status"] == "valid"

    async def test_shorter_window(self, hass, frozen_now, events):
        coord = await self._coord_with_window(hass, 1)
        await _receive(coord, "KE5YIM-7", f"x {_code(_SECRET_A, steps_ago=3)}", "1")
        assert _last(events)["totp_status"] == "invalid"
        await _receive(coord, "KE5YIM-7", f"x {_code(_SECRET_A, steps_ago=2)}", "2")
        assert _last(events)["totp_status"] == "valid"

    async def test_longer_window(self, hass, frozen_now, events):
        coord = await self._coord_with_window(hass, 10)
        await _receive(coord, "KE5YIM-7", f"x {_code(_SECRET_A, steps_ago=20)}", "1")
        assert _last(events)["totp_status"] == "valid"

    async def test_options_flow_saves_window(self, hass, no_io):
        entry = await _setup_entry(hass)
        result = await _open_totp_menu(hass, entry, "totp_settings")
        assert result["step_id"] == "totp_settings"
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_TOTP_WINDOW: 2}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert entry.options[CONF_TOTP_WINDOW] == 2
        assert entry.options["host"] == "rotate.aprs.net"
