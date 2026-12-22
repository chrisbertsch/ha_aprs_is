# CLAUDE.md — APRS-IS Home Assistant Integration

Context for AI-assisted development on this project.

## What this project is

A custom integration (`custom_components/aprs_is`), distributed through the Home Assistant Marketplace (HACS on HA older than 2026.11), that connects Home Assistant to the APRS-IS network. It maintains a persistent TCP connection to APRS-IS and an optional concurrent KISS TNC connection, over TCP (e.g. Direwolf) or a serial port (local RS-232/USB, ESPHome serial proxy, or a serial device server), parses incoming APRS packets via `aprslib`, and exposes HA entities for positions, weather, and messages.

## Repository layout

```
custom_components/aprs_is/
  __init__.py          # Entry setup/teardown, service registration
  coordinator.py       # APRS-IS + KISS TNC connections, packet parsing, callbacks, outbound routing
  config_flow.py       # Initial setup + multi-step options flow
  kiss.py              # KISS framing + AX.25 UI encode/decode (no third-party deps)
  sensor.py            # All sensor entities (including KISS TNC stats sensors)
  device_tracker.py    # Position tracker entities
  geo_location.py      # Geo location (map pin) entities
  weather.py           # WeatherEntity entities
  symbols.py           # APRS symbol table lookup (aprs_symbol_name helper)
  totp.py              # TOTP (RFC 6238, stdlib only) + TotpStore (private Store)
  const.py             # All constants (no logic)
  manifest.json        # HA manifest (aprslib>=0.7.2)
  services.yaml        # Action UI descriptors
  strings.json         # UI strings (source of truth)
  translations/en.json # English translation (mirrors strings.json exactly)
blueprints/automation/aprs_is/
  aprs_totp_command.yaml  # Blueprint: run actions for a TOTP-authenticated command
.github/workflows/
  validate.yml         # Runs on push/PR: HACS validation, hassfest, ruff
  release.yml          # workflow_dispatch: bumps manifest version, tags, creates GH release
```

## Key architectural decisions

### Terminology
A full APRS identifier like `KE5YIM-9` is called a **callsign**; the `-9` suffix is the **SSID**. The integration uses "callsign" throughout (the full identifier including any SSID suffix). "SSID" alone only appears in descriptions where it refers specifically to the numeric suffix.

### Login callsign is connection-only
The callsign used to log in to APRS-IS (e.g. `KE5YIM` or `KE5YIM-1`). SSID is optional. It is used purely as a credential and to receive inbound messages. It gets no device tracker. Everything else is a sub-device under the connection device. Can be changed via the **Reconfigure** option in the integration's `⋮` menu.

### entry.data vs entry.options
`entry.data` holds only the two true credentials: `callsign` and `passcode`. Everything else — including `host` and `port` — lives in `entry.options` and is changed via the options flow. This is intentional: host/port are connection behaviour, not identity. The coordinator reads host/port from `entry.options` with defaults (`rotate.aprs.net:14580`). `aprs_is_configured` checks `entry.options.get(CONF_HOST)`.

### Passcode handling
The passcode is never logged or sent back to the frontend. The login line is sent with `_write_line()`, which never logs, and a masked version is logged separately. Everything else goes through `_raw_write()`, which logs the line. Both config flow steps use a password `TextSelector` and `_validate_passcode()`, and the passcode is stored as an int. In the reconfigure step a blank passcode keeps the stored one, unless the base callsign changes: the passcode is derived from it, so a new one is required (`passcode_required`).

### Options fields that can be empty
Use `_optional(key, value)` in `config_flow.py` (a `suggested_value`), never `default=`. The frontend leaves a cleared field out of the submitted data, so a `default` silently puts the old value back. Read such fields with `user_input.get(key, "")`. An empty host disables APRS-IS, an empty RF path transmits direct, and an empty beacon comment sends none.

### Options flow menu order
`aprs_is` → `kiss_tnc` (→ `kiss_tnc_tcp` or `kiss_tnc_serial`) → `station_beacon` → `wx_beacon` → `stations` → `weather_stations` → `totp` (→ `add_totp` → `totp_confirm`, `remove_totp`, or `totp_settings`). This groups by function: connections first, then outbound beacons, then inbound station tracking, then message authentication.

### Stations (`CONF_STATIONS`)
A single unified list replaces the old monitored/tracked split. Each entry has `callsign` and `position_type` (`none` / `device_tracker` / `geo_location`). Any callsign can be added — there is no base-callsign restriction.

**My stations** are determined at runtime via `coordinator.is_my_callsign()`: if the station's base callsign matches the login's base callsign, it is one of your stations. This distinction currently affects only the device model label ("My Station" vs "Tracked Station"). The notify platform has been removed — use `aprs_is.send_message` instead.

Each station gets three sensors: `CallsignRxPacketsSensor`, `LastSeenSensor`, and `SymbolSensor`. Weather stations get the same three plus the full set of `WeatherSensor` entities. `SymbolSensor` reads `symbol_table` and `symbol` from the parsed aprslib packet and looks them up in `symbols.APRS_SYMBOL_NAMES` to produce a human-readable state (e.g. "Car", "Weather Station"). It falls back to the raw two-character string for unknown codes. Overlay symbols (digit or letter as the table char) are looked up in the alternate table with the overlay appended.

### Message ACK and retry
Outbound messages sent as the login callsign include a `{NNNNN` message number (no closing brace — APRS spec) and are retried up to 6 times (`_MSG_RETRY_DELAYS`) until an ACK is received. When `from_call` differs from the login callsign, no message number is added and no retry occurs, since ACKs would be addressed to a callsign we don't receive messages for.

Incoming ACKs are detected via `packet.get("response") == "ack"` (aprslib's parsed field) with a fallback to `message_text.startswith("ack")`. REJ packets are silently discarded.

ACK receipt and retry are **transport-agnostic**: an ACK arriving via either APRS-IS or KISS TNC cancels the retry task (keyed on `(sender, msgid)`). Retry attempts use the `transport` value captured at send time — `auto` uses `_tx_order()` on each attempt (enabling failover without resetting the retry count); explicit `aprs_is` or `kiss_tnc` sticks to that transport across all retries.

### Push-based coordinator (not DataUpdateCoordinator)
`AprsIsCoordinator` runs two independent persistent TCP listener loops — one for APRS-IS and one for the optional KISS TNC — each with exponential backoff reconnect (5s → 300s). Both loops run concurrently and feed the same entity callback pipeline via `_process_packet()`. Entities register callbacks and are notified on each packet. There is no polling.

Either transport can run without the other. `_start_tasks()` is the only place that starts loops, used by both `async_start()` and `async_reconnect()`. `async_reconnect()` also notifies entities that both transports are down, because a transport that was just disabled has no loop left to do so. Per-callsign entities are available while `coordinator.any_connected` and must refresh on both `CONNECTION_STATUS_TYPES`. The connection device's packet and message counters follow APRS-IS only. The beacon loops run when either transport is configured and wait for `_can_transmit(transport)`, so a beacon that is due during an outage goes out on reconnect.

### KISS TNC transport (`kiss.py`)
Pure-Python KISS framing and AX.25 UI encode/decode with no third-party dependencies. Used by the coordinator for both inbound frame parsing and outbound packet encoding.

**Connection type** (`CONF_KISS_CONNECTION`: `none` / `tcp` / `serial`). Use `coordinator.kiss_connection_type(options)` to read it, never the raw option: entries created before serial support have no `CONF_KISS_CONNECTION`, and for them a non-empty `kiss_host` means `tcp`. `coordinator._kiss_open()` is the only place that differs by type. TCP uses `asyncio.open_connection`. Serial uses `serialx.open_serial_connection(url=..., baudrate=...)`, which returns the same stream reader/writer, so everything after opening is shared.

**Serial ports go through serialx**, HA's serial library. One URL field covers every kind of port: a local path (`/dev/serial/by-id/...`), an ESPHome serial proxy (`esphome-hass://esphome/<entry_id>?...`, handled by HA's `esphome` integration), and serial device servers (`socket://host:port`, `rfc2217://host:port`). The options flow uses `selector.SerialPortSelector()`, which lists local ports and serial proxy ports and has a manual URL entry. These need HA 2026.5+, below the 2026.8 minimum. The manifest lists `"dependencies": ["usb"]`. That guarantees serialx is installed and registers the `esphome-hass://` stub, which fails with `ConfigEntryNotReady` until ESPHome loads (the KISS loop simply retries). serialx is not in `requirements`, because HA itself requires it. **Which serialx version users get depends on their HA release**: HA 2026.8 ships serialx 1.8.2, HA 2026.12 ships 1.15.1. Only use serialx APIs that exist in 1.8.2: `open_serial_connection(url=..., baudrate=...)` and `SerialException`. Don't use `redact_uri`, which is newer; `coordinator.redact_port_url()` replaces it. An import error here breaks the whole integration for everyone on older HA, TCP-only users included. The tests only run against the latest HA, so check by installing `homeassistant==2026.8.0 serialx==1.8.2` in a scratch venv, then importing every module and doing a `socket://` round trip.

**Unreachable TNC logging** follows HA's log-once rule. `_log_kiss_unreachable()` logs one WARNING when the TNC can't be reached (a failed open, or the TNC closing the connection, which raises `ConnectionError`). Later retries log at DEBUG. One INFO "reachable again" is logged on reconnect. The address in these messages comes from `kiss_target`, with serial URLs redacted.

**The serial port option key is `serial_port`** (`CONF_KISS_SERIAL_PORT`), not `kiss_serial_port`. HA's serial port list (`homeassistant/components/usb/consumers.py`) uses this key to show which integration is using a port. The options flow drops the key when the connection type is not `serial`, so a stale value doesn't keep claiming the port.

Inbound: raw TCP/serial bytes → KISS frame assembly (FEND delimiters) → unescape → `parse_ax25_frame()` → reconstruct APRS-IS format string → `_handle_kiss_line()` → local filter (FROM configured stations OR messages TO login callsign) → `_process_packet()`.

Outbound: APRS-IS format string → extract source + info → `encode_ax25_ui(source, "APRS", rf_path_digipeaters, info)` → `encode_kiss_frame()` → write to the TCP socket or serial port.

### TOCALL
All outbound packets use `APRS_TOCALL = "APZHA"` as the AX.25 destination field (the TOCALL). `APZ` is the experimental/unregistered prefix per the APRS spec; `HA` identifies Home Assistant. The intent is to register a permanent TOCALL via aprs.org/aprs11/tocalls.txt before a stable release. To change it later, update only `APRS_TOCALL` in `const.py` — all packet formatters and the KISS TNC encoder reference it.

### Outbound transmit routing
`_tx_order()` returns transports in preferred order based on `CONF_TX_PRIMARY` (`aprs_is` or `kiss_tnc`). `_send()`, `_send_ack()`, and `_message_retry_loop()` all use `_tx_order()` for consistent routing. The passcode `-1` receive-only guard is scoped to the APRS-IS branch only — KISS TNC transmit is independent of the APRS-IS passcode.

Per-transport stats are tracked separately: `rx_packets`/`tx_packets`/`tx_messages` for APRS-IS; `kiss_rx_packets`/`kiss_tx_packets`/`kiss_tx_messages` for KISS TNC. Four KISS TNC sensors are registered under a dedicated device when `kiss_configured` is True.

### Per-service-call transport and NOGATE

Every outbound action accepts `transport` and `nogate` keyword arguments (and corresponding service call fields).

`transport` values: `auto` (use `_tx_order()` with fallback), `aprs_is` (APRS-IS only), `kiss_tnc` (KISS TNC only), `both` (send on both simultaneously). `both` is excluded from `send_message` — APRS radios deduplicate messages by `(from_call, msgid)` but behavior varies enough that duplicate delivery is unacceptable.

When `transport == TRANSPORT_BOTH`, `_send()` sends on APRS-IS first, then KISS TNC. NOGATE is forced on the KISS copy only when APRS-IS is connected and has a valid passcode — this prevents nearby IGates from re-injecting the RF copy back onto APRS-IS. If APRS-IS is disconnected or receive-only, NOGATE is not forced so IGates can pick up the RF copy and inject it onto APRS-IS. Both transport counters are incremented. If only one transport is available, that one is used with no error.

`nogate=True` appends `,NOGATE` to the AX.25 digipeater path in `_kiss_write_packet()`. It is silently ignored for APRS-IS transmissions.

For `send_message`, the chosen `transport` and `nogate` values are captured at call time and passed through to `_message_retry_loop()`, which uses them consistently across all retry attempts.

### Outbound actions

Eight actions are registered under the `aprs_is` domain: `send_message`, `send_bulletin`, `send_announcement`, `send_wx_report`, `send_wx_report_from_entities`, `send_object`, `delete_object`, and `send_position`.

Actions are registered once in `async_setup` (hence `CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)`) and are never removed, per HA's guidance. `_get_coordinator()` resolves the target at call time from `hass.config_entries.async_loaded_entries(DOMAIN)` only, so a call while no entry is loaded (disabled, failed, unloaded) raises `ServiceValidationError` instead of reaching a stopped coordinator.

`send_wx_report` takes raw values in specific units (°F, mph, hundredths-of-inch, etc.) — useful with templates.

`send_wx_report_from_entities` takes HA entity IDs; the handler in `__init__.py` reads each entity's state and `unit_of_measurement` and converts using `homeassistant.util.unit_conversion` (`TemperatureConverter`, `PressureConverter`, `SpeedConverter`). Rain is converted with simple math (mm → hundredths of an inch). Unavailable or non-numeric entities are silently skipped. `_build_wx_packet()` never turns a missing value into 0: missing wind is sent as dots (`.../...g...`) and missing rain fields are left out.

`send_position` sends a standard APRS position report (`!` packet). Speed is taken in mph and converted to knots for the course/speed data extension. Altitude goes in the comment as `/A=XXXXXX` (feet). Symbol defaults to `/>` (car).

### aprslib unit conversions — important gotcha
aprslib converts raw APRS values to metric/SI in its parsed output. Do NOT assume raw APRS units:

| Field | aprslib output | Notes |
|---|---|---|
| `weather.temperature` | Celsius | APRS packet stores °F |
| `weather.wind_gust` | m/s | Correctly converted from mph |
| `weather.rain_*` | mm | Converted from hundredths-of-inch |
| `weather.pressure` | hPa | Correct, no conversion needed |
| `speed` (top-level) | km/h | **Bug**: aprslib treats mph wind speed as knots — we correct with `/ 1.852 * 0.44704` to get m/s |
| `course` (top-level) | degrees | Correct |

Wind speed and direction for WX packets are **not** in the `weather` sub-dict. aprslib puts them at the top level as `speed` and `course`. Both `WeatherSensor._handle_callback` and `AprsWeatherEntity._handle_callback` merge these into the wx dict with the knots-correction applied.

### Device hierarchy
All tracked callsigns and weather stations are sub-devices under the connection device using `DeviceInfo(via_device_id=coordinator.connection_device_id)`. HA renders this as a device hierarchy in the UI.

`via_device_id` takes the parent's device **registry id**, not an identifier tuple (the old `via_device=(DOMAIN, callsign)` form is deprecated and stops working in HA 2027.8; `via_device_id` needs HA 2026.8+). So `async_setup_entry` registers the connection device explicitly via `_async_register_connection_device()` before forwarding platforms and stores its id on `coordinator.connection_device_id`. The connection device's name/manufacturer/model live only in that helper; the connection sensors' `DeviceInfo` carries just its identifier.

### Config entry updates and reloads
`_async_options_updated` is the single update listener for both the options flow and the reconfigure flow. It always removes devices for callsigns no longer configured. If `entry.data` differs from `coordinator.started_with_data` (credentials changed via reconfigure), it calls `async_schedule_reload` for a clean restart; otherwise it does the lightweight platform reload + `async_reconnect()`. The reconfigure flow therefore uses `async_update_and_abort`, not `async_update_reload_and_abort` — HA warns when an entry with an update listener is also reloaded by the flow.

### TOTP message authentication (`totp.py`)
Senders add a 6-digit TOTP code as the last word of a message to the login callsign (`porch light on 482913`). There is one secret per **base** callsign (any SSID), and any number of callsigns can be enrolled.

- **Storage:** secrets, the last accepted time step, recent failures and `locked_until` live in `TotpStore`. It wraps `Store(..., f"aprs_is.{entry_id}.totp", private=True, atomic_writes=True)`, so the file is mode 0600, like HA's own login TOTP. They are **never** in `entry.options`. The options-flow TOTP steps write through `entry.runtime_data.totp` and finish with the options unchanged, so the update listener doesn't fire. `async_setup_entry` loads the store (separately from `async_start`, which tests mock). `async_unload_entry` flushes it and `async_remove_entry` deletes it.
- **Check order:** `_handle_incoming_message` dedups by `(from, msgid, text)` **before** validating, and before any await. The text is in the key so a spoofed message that guesses the next msgid can't make the real one a duplicate. Messages without a msgid are deduped too when they carry a code from an enrolled callsign, so a copy over the other transport isn't a false `replayed`. `_authenticate_message` then returns `duplicate`, `not_configured`, `missing`, or `TotpStore.verify()`'s `locked_out`, `invalid`, `replayed` or `valid`. Every copy is still ACKed. Duplicates are never re-checked, so a retried typo counts as one failure and a good code's retry isn't reported as a replay.
- **Window and lockout:** a code is accepted from `CONF_TOTP_WINDOW` minutes in the past (option `totp_window`, 1–10, default 3, set in the options flow's TOTP **Settings** step) to 1 step in the future. Replay is strictly-newer: a step `<= last_step` is `replayed`. 5 invalid codes in 15 minutes start a lockout. Its length escalates through `TOTP_LOCKOUT_DURATIONS` (15 min, 1 h, 4 h, then 24 h) using the stored `lockouts` count, which a valid code resets. `verify()` returns `VerifyResult(status, locked_for)`. All constants are `TOTP_*` in `const.py`.
- **Security notifications:** `_notify_totp_security` creates a persistent notification (id `aprs_is_totp_security_<BASE>`, replaced each time) when a lockout starts or a code is `replayed`. Duplicates and plain invalid codes don't notify. The README's "Security considerations" covers the limits of the design (the code isn't bound to the command text). `verify()` is synchronous so check-and-mark can't interleave between transports.
- **Event fields:** `_process_packet` merges `totp_valid`, `totp_status`, `command` (text without the code), `command_normalized` (lowercase, single-spaced, for matching in trigger `event_data` without a template), `base_callsign` and `duplicate` into the message events. Only messages to the login callsign get them, not ACK/REJ. `parsed` is unchanged.
- **Setup UI:** the options flow shows the `otpauth://` URI with HA's `QrCodeSelector` (as in core's `otp` integration). It saves only after a correct code is entered.
- **Blueprint:** `blueprints/automation/aprs_is/aprs_totp_command.yaml` triggers on `event_data: {totp_valid: true}`. It lives outside `custom_components` because HA only auto-installs blueprints for core integrations. The README links to it with a My-link import badge (pointing at `main`).
- **Examples:** in docs, tests and blueprints, use only `KE5YIM` or `NOCALL` as callsigns, and harmless actions (lights).

### Message deduplication
APRS-IS can deliver the same message multiple times. The coordinator keeps a rolling 2-hour dedup window by `(from_call, msgid)` to suppress duplicate persistent notifications.

### Server-side filter
`coordinator._build_filter()` builds the APRS-IS filter string from options. All callsign lists within each filter term are sorted alphabetically for consistency:
- `b/` — FROM all configured stations + weather stations
- `g/` — messages TO the login callsign only

## Python / tooling

- **Python 3.14.2+** required (HA 2026.8+, the minimum in `hacs.json`). Install via pyenv if needed.
- **Virtual env**: `.venv/` at repo root — `source .venv/bin/activate`
- **Linter**: ruff. Install if needed: `pip install ruff`. Run: `ruff check --fix custom_components/aprs_is/`
- **Syntax check**: `python -c "import ast, pathlib; [ast.parse(f.read_text()) for f in pathlib.Path('custom_components/aprs_is').glob('*.py')]"` (use venv Python — system Python is too old for 3.14 syntax)
- **aprslib version**: the manifest requires `aprslib>=0.7.2`, a minimum rather than a pin, because HA core's own `aprs` integration depends on aprslib (pinned `==0.7.2` in HA 2026.12) and hassfest rejects a custom integration pinning a package HA depends on. Tests pin `==0.7.2` for reproducibility. 0.7.3 does not exist — check PyPI before assuming a newer version. **If aprslib ever releases a new version, check the `speed` knots bug below**: our `/ 1.852 * 0.44704` correction would double-convert if aprslib fixes it, and with `>=` users could get the new version through HA.

## Tests

Unit tests live in `tests/`. Run with:

```
source .venv/bin/activate
python -m pytest tests/ -v
```

Install test deps if needed:
```
pip install "pytest-homeassistant[bluetooth]==2026.12.1" aprslib==0.7.2
```

`serialx`, `aiousbwatcher` and `aiohasupervisor` are requirements of HA's `usb` integration (and of `hassio`, which `usb` imports). `aprs_is` depends on `usb`, and plain `pytest-homeassistant` does not install integration requirements. Keep the `[bluetooth]` extra: it pins all three, plus `habluetooth`, to the versions that HA release ships. Without it pip installs the newest `habluetooth`, which removed a function (`recover_adapter`) the package's autouse fixture patches, so every test errored.

**Fixture name gotcha**: `pytest-homeassistant` has an autouse fixture called `mock_network`, and `test_setup.py` defines its own `mock_network`, which overrides it. Do not import that fixture into another test module: it would replace HA's autouse fixture there and silently stub out the coordinator in every test in that module. `test_kiss_serial.py` uses its own `no_io` fixture for this reason.

**How the test environment works**: `pytest-homeassistant` is Home Assistant's official test package (published from `home-assistant/core`, versioned in lockstep with HA). Each release pins the exact `homeassistant`, `pytest` and `pytest-asyncio` versions, so it is the only test pin to bump — set it to the HA release you want to test against. It provides a `hass` fixture that runs a full in-memory HA instance per test, with custom integrations enabled by default (no `enable_custom_integrations` fixture needed). Use `MockConfigEntry` from `pytest_homeassistant.common` to create config entries. All imports work against the real packages — no stubs needed.

The `[tool.pytest.ini_options]` in `pyproject.toml` follow the package README; keep `addopts = "-p no:respx"` (lets HA install its httpx alias before respx loads — without it the plugin fails to start).

Do **not** install the old `pytest-homeassistant-custom-component` alongside it (overlapping fixtures). That package is discontinued; its last release pins HA 2026.10.4.

**What is covered**:
- `kiss.py` — full encode/decode + roundtrip coverage (`tests/test_kiss.py`)
- `symbols.py` — all table lookups and overlay branches (`tests/test_symbols.py`)
- `coordinator.py` pure functions — `_lat_to_aprs`, `_lon_to_aprs`, `_classify_packet` (`tests/test_coordinator_utils.py`)
- `coordinator.py` packet formatters — `_build_wx_packet`, `_build_object_packet` (`tests/test_packet_formatters.py`)
- Upgrade safety (`tests/test_upgrade.py`): a KISS-over-TCP entry saved by a pre-serial release (no `kiss_connection` option) is set up with the real coordinator against a fake TNC on a local TCP port. It connects, receives, transmits, keeps its "TCP KISS" device, and stays the same after being re-saved in the options flow. An entry without a KISS host stays disabled
- KISS over serial (`tests/test_kiss_serial.py`): connection-type resolution including legacy entries, `kiss_configured`, a real serialx round-trip (RX and TX) through a `socket://` URL against a local TCP server, the KISS options sub-steps (TCP / serial / none), and the KISS device model label
- TOTP (`tests/test_totp.py`): RFC 6238 vectors, the window edges, `split_code`. Coordinator handling covers valid, replayed, older-after-newer, SSIDs, not configured, missing, invalid, lockout and its expiry, independent users, radio-retry duplicates (ACKed, not counted as failures), and the fields on both events. Hardening covers: a spoofed msgid not blocking the real message, copies without a msgid deduped, escalating lockouts (cap, reset on valid, survives restart), security notifications (lockout once, replay, none for duplicates/invalid), and the window option (default 3 min, shorter, longer, options-flow save). Also covered: persistence across a new coordinator, the private store, the options-flow enroll (QR data, wrong/right code, options unchanged, no reload) plus duplicate, remove and the not-loaded abort, and the blueprint end to end (runs once, ignores duplicate/replayed/other commands, allowed-callsigns filter)
- `coordinator.py` HA-coupled logic — `_build_filter`, `_tx_order`, `_send`, `_handle_kiss_line`, `is_my_callsign`, `_is_duplicate_message`, `_check_rate_limit`, `_next_msg_id` (`tests/test_coordinator.py`)
- APRS-IS login line (`tests/test_login.py`; also checks the passcode is masked in the debug log): the real coordinator logs in to a fake APRS-IS server on a local TCP port and reports the version from `manifest.json` (read at connect time via `async_get_integration`, so the release workflow's manifest bump is the only version to update)
- KISS TNC without APRS-IS (`tests/test_kiss_only.py`): entities and both beacons against a fake TNC, no APRS-IS loop after a reconnect, the disabled transport reported to entities, `_can_transmit`, and transmitting with an empty RF path
- Config and options fields (`tests/test_config_fields.py`): passcode validation, masking and keep/require rules, and clearing every optional field
- End-to-end setup (`tests/test_setup.py`) — entry setup/unload with TCP mocked out, entity creation, device hierarchy (`via_device_id`), packets → entity state, options change (light path), reconfigure (full reload, connection device replaced), options/user flow entry points. An autouse fixture fails any test during which HA logs a "Detected that custom integration 'aprs_is' …" deprecation report, so new HA deprecations surface in CI.

**What is NOT covered**:
- Message retry loop (`_message_retry_loop`)
- Most options-flow sub-steps (station add/edit/remove, KISS TNC form validation)
- Service handler bodies (routing to the loaded coordinator and the not-loaded error are covered in `test_setup.py`; per-action argument handling is not)

CI runs the full test suite on every push and PR (`.github/workflows/validate.yml`, `test` job).

## Running hassfest locally

Docker isn't usable here, so run hassfest from a shallow HA core checkout instead. The hassfest action's Dockerfile does the same thing.

```
git clone --depth 1 --branch 2026.12.1 https://github.com/home-assistant/core.git <core>
cd <core>
pip install pipdeptree tqdm ruff -c homeassistant/package_constraints.txt -r requirements.txt   # versions: requirements_test*.txt
pip install --no-deps --config-settings editable_mode=compat -e packages/hassfest
python -m script.hassfest --action validate --integration-path <repo>/custom_components/aprs_is
```

Use a venv separate from `.venv`. An unknown manifest `connectivity` value is only a **WARNING** in hassfest; `hacs/action` treats it as an error. So check the output for warnings, not just `Invalid integrations: 0`. `hacs/action` can't run locally in a useful way: it validates the repository as it is on GitHub (API + pushed ref), so it runs in CI on PRs.

## Strings / translations

`strings.json` is the source of truth. `translations/en.json` must mirror it exactly. Both files must be updated together whenever the config flow gains new steps or fields. The options flow uses `async_show_menu` for navigation — menu step strings go under `menu_options`, not `data`.

## What is NOT implemented (deferred)

- **APRS telemetry** (Tier 1 raw channels) — out of scope for now
- **Bulletin reception** — decided against; would need range filter + dedup and adds complexity

## Testing in HA

Copy `custom_components/aprs_is/` to `<ha-config>/custom_components/aprs_is/` and restart. No GitHub release required for local testing. Check **Settings → System → Logs** for import errors.

## Releasing

Use the `release` workflow (`workflow_dispatch`) in GitHub Actions. It takes a semver version input, validates it, updates `manifest.json`, commits, tags, and creates a GitHub Release. The Marketplace (and HACS) take the version from the latest **published GitHub Release** — a tag alone is not enough — and it must match `manifest.json` `version`. `hacs.json` `homeassistant` is the minimum HA version; the Marketplace won't offer a release to older installs.

## Distribution (Marketplace / HACS)

Since HA 2026.11 standalone HACS is replaced by the built-in **Marketplace** (Settings → Marketplace); HACS installs migrate automatically. Same catalog (`hacs/default`), same `hacs.json`, same CI checks (`hacs/action` with `category: integration` + hassfest, both run on push, PR and nightly). This repo is **not** in the `hacs/default` catalog: users add it with **Add from link** (needs a GitHub connection) or the README's `hacs_repository` My-link badge, which opens HACS before 2026.11 and the Marketplace after.

- **README**: GitHub-only parts (badge, install steps) sit between `<!-- ha-marketplace:exclude-start -->` and `<!-- ha-marketplace:exclude-end -->`; the Marketplace (2026.12+) omits them when it shows the README.
- **manifest `categories`** (1–3, used for Marketplace filtering): `presence_location.trackers` (same as HA core's `aprs`), `messaging_notifications`, `sensors`. `weather_alerts` is deliberately **not** used — it means forecasts/air quality/public warnings, not station observations. **`connectivity`**: `cloud` (APRS-IS) + `network` (KISS TNC over TCP) + `serial` (KISS TNC over a serial port or ESPHome serial proxy). Valid values: `homeassistant/generated/integration_categories.json` and `integration_connectivity.json`; `hacs/action` fails on unknown ones.
- **Brand**: `custom_components/aprs_is/brand/icon.png` (required).
