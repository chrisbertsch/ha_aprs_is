# APRS-IS Integration for Home Assistant

Connect Home Assistant to the [APRS-IS](http://www.aprs-is.net/) network (Automatic Packet Reporting System — Internet Service). Monitor positions, weather stations, and messages for your callsigns and any other amateur radio stations you want to track. Optionally connect a KISS TNC, over TCP (e.g. [Direwolf](https://github.com/wb2osz/direwolf)) or a serial port (including an ESPHome serial proxy), to receive simultaneously from RF and transmit over the air.

## Requirements

- Home Assistant 2026.8 or later
- A valid amateur radio callsign, and an APRS-IS passcode to transmit through APRS-IS
- Use passcode `-1` for receive-only mode on APRS-IS (outbound still works via KISS TNC if configured)
- Optional: a KISS TNC, reachable over TCP (e.g. Direwolf with `KISSPORT 8001`) or a serial port (RS-232/USB on the HA host, or remotely through an ESPHome serial proxy)

<!-- ha-marketplace:exclude-start -->
## Installation

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=chrisbertsch&repository=ha_aprs_is&category=integration)

The button opens this repository in your own Home Assistant and offers to add it: in the Marketplace on Home Assistant 2026.11 and later, or in HACS on older versions.

### Marketplace (Home Assistant 2026.11 and later)

1. Go to **Settings → Marketplace**
2. In the upper-right corner, select **Add from link**
3. Enter `chrisbertsch/ha_aprs_is` and select **Add**
4. Open **APRS-IS** and select **Install**

Adding a repository from a link needs the Marketplace to be connected to GitHub; it asks you to connect if it isn't yet.

### HACS (Home Assistant 2026.8 – 2026.10)

1. In HACS, open the three-dot menu and select **Custom repositories**
2. Add `https://github.com/chrisbertsch/ha_aprs_is` with category **Integration**
3. Search for **APRS-IS** and install
4. Restart Home Assistant

### Manual

Copy the `custom_components/aprs_is` folder into your HA config's `custom_components/` directory and restart.
<!-- ha-marketplace:exclude-end -->

## Initial Setup

Go to **Settings → Devices & Services → Add Integration** and search for **APRS-IS**.

| Field | Description |
|---|---|
| Callsign | Your login callsign, optionally with SSID (e.g. `KE5YIM` or `KE5YIM-1`) |
| Passcode | Your APRS-IS passcode. Use `-1` for receive-only on APRS-IS, or if you only use a KISS TNC |

The login callsign is used only to authenticate the connection and receive inbound messages. All stations are configured separately in Options. To change callsign or passcode later, use **Reconfigure** from the integration's `⋮` menu. The stored passcode isn't shown there: leave the field empty to keep it. If the callsign changes (other than its SSID), enter the new callsign's passcode.

## Options

Open the integration and click **Configure** to access the multi-step options menu.

### APRS-IS

| Option | Description |
|---|---|
| Server | APRS-IS server hostname (default: `rotate.aprs.net`). Leave empty to disable APRS-IS and use KISS TNC only |
| Port | TCP port (default: `14580`) |
| Event rate limit | Max received packets per second that fire HA events, across all stations. `0` = unlimited (default) |

### KISS TNC

Connect a KISS TNC to receive APRS packets from RF simultaneously with APRS-IS and to transmit over the air.

| Option | Description |
|---|---|
| Connection | `None` (disabled), `TCP`, or `Serial port`. A second page then asks for the connection details |
| RF digipeater path | AX.25 path for outbound RF packets (default: `WIDE1-1,WIDE2-1`). Leave empty to transmit direct, without digipeaters |
| Primary transmit transport | Which transport to use first for outbound packets. The other is used as automatic fallback if the primary is unavailable |

**TCP** (e.g. Direwolf):

| Option | Description |
|---|---|
| Host | Hostname or IP of the KISS TNC (e.g. `localhost`) |
| Port | TCP port (Direwolf default: `8001`) |

**Serial port** (a hardware TNC such as a Kantronics, TNC-X, Mobilinkd or NinoTNC, or a radio with a built-in TNC):

| Option | Description |
|---|---|
| Serial port | Pick a port from the list or enter one manually. The list shows ports on the Home Assistant host (RS-232 adapters, USB TNCs) and, under **Serial proxies**, ports shared by ESPHome devices. You can also enter a serial device server URL such as `socket://192.168.1.10:4001` or `rfc2217://192.168.1.10:4001` |
| Baud rate | Must match the TNC's serial speed (default: `9600`). Not used for `socket://` URLs: set the speed on the device server |

The TNC must already be in KISS mode. Many hardware TNCs start in command mode and need to be switched to KISS once (for example `KISS ON` then `RESTART` on Kantronics models). Check your TNC's manual.

#### ESPHome serial proxy

An [ESPHome serial proxy](https://esphome.io/components/serial_proxy/) turns an ESP32 wired to the TNC's serial port into a network serial port that Home Assistant can use, so the TNC and radio can sit away from the Home Assistant host. For RS-232 TNCs, put an RS-232 level shifter (e.g. a MAX3232 module) between the ESP32's UART pins and the TNC. Connecting them directly can damage the ESP32.

```yaml
api:

uart:
  - id: tnc_uart
    tx_pin: GPIO17
    rx_pin: GPIO16
    baud_rate: 9600
    tx_buffer_size: 512  # ESP32: room for a whole KISS frame (the proxy has no write flow control)

serial_proxy:
  - id: tnc_proxy
    uart_id: tnc_uart
    name: KISS TNC
    port_type: RS232
```

After the ESPHome device is added to Home Assistant, its port appears under **Serial proxies** in the serial port list while the device is online. The serial proxy is still marked experimental in ESPHome, and a port serves one client at a time. If the ESPHome device is offline, the KISS connection keeps retrying and reconnects on its own when the device comes back.

**Transmit routing:** Both APRS-IS and KISS TNC are equals — either can be set as primary with the other as fallback. The integration checks live connection state on every outbound packet, so failover and recovery are seamless and automatic. Message retry loops continue across transport changes without resetting the retry count.

**Receive:** Both connections run concurrently. Packets from RF are filtered locally to your configured stations (mirrors the APRS-IS server-side filter). Duplicate packets arriving on both transports are harmless — entity state updates are idempotent and the message dedup window handles messages.

**ACKs:** Outbound ACKs and incoming ACK receipt use the same transport-agnostic routing. An ACK arriving via either transport cancels the retry loop regardless of which transport sent the original message.

### Station Beacon

Periodically transmit a position report for the login callsign using the Home Assistant home location.

| Option | Description |
|---|---|
| Beacon interval | Transmit every N minutes. `0` = disabled |
| Comment | Free-text comment appended to the position packet. Defaults to "Home Assistant". Leave empty for no comment |
| APRS symbol | Two-character symbol (table + code). Examples: `/-` = house (default), `/>` = car, `/k` = truck |
| Transport | Which transport to use: `auto` (default), `both`, `aprs_is`, or `kiss_tnc` |

### Stations

Add any APRS callsign to track. For each station, choose a position tracking mode:

| Mode | Description |
|---|---|
| None | Packet count and last-seen only |
| Device Tracker | Integrates with HA zones and presence detection |
| Map Pin (Geo Location) | Shows a position pin on the HA map |

Stations whose base callsign matches the login callsign are considered **my stations**. Each station gets:
- Packets Received sensor
- Last Heard timestamp sensor
- Symbol sensor (human-readable APRS symbol name, e.g. "Car", "House", "Digipeater")
- Device tracker or map pin (if enabled)

### Weather Stations

Add any APRS weather station callsign. Each gets a full set of weather sensors (temperature, humidity, pressure, wind, rain, luminosity), a Symbol sensor, and a HA Weather entity.

### Weather Beacon

Automatically transmit an APRS weather report on a schedule using your Home Assistant sensor entities.

| Option | Description |
|---|---|
| Beacon interval | Transmit every N minutes. `0` = disabled |
| From callsign | Callsign to send the beacon as (e.g. `KE5YIM-13`). Leave blank to use the login callsign |
| Comment | Free-text comment appended to the packet. Defaults to "Home Assistant". Leave empty for no comment |
| Latitude / Longitude override | Override the WX station coordinates. Defaults to the HA home location |
| Temperature sensor | Any °C / °F / K sensor — converted automatically |
| Humidity sensor | Relative humidity sensor (%) |
| Pressure sensor | Any hPa / mb / inHg / PSI / kPa sensor — converted automatically |
| Wind direction sensor | Degrees |
| Wind speed / gust sensors | Any mph / km/h / m/s / kn sensor — converted automatically |
| Rain last 1h / 24h / since midnight | mm or inch precipitation sensors |
| Luminosity sensor | Solar irradiance (W/m²) |
| Staleness sentinel entity | Optional. If set, this entity must have updated within the max data age or the beacon is suppressed — useful for an uptime sensor or similar always-updating entity. If not set, the beacon is suppressed if none of the configured sensor entities have updated within the beacon interval (or max data age, whichever is longer) |
| Max data age | How stale the sentinel entity (or any configured sensor entity) can be before the beacon is skipped |
| Transport | Which transport to use: `auto` (default), `both`, `aprs_is`, or `kiss_tnc` |

All sensor fields are optional. Values from unavailable or non-numeric entities are left out of the packet, or sent as "no data" where the APRS format requires the field (such as wind).

### Message authentication (TOTP)

Enroll the callsigns allowed to send authenticated commands. Each one gets its own authenticator app secret. **Settings** sets how long a code stays valid (default 3 minutes). See [Message authentication (TOTP)](#message-authentication-totp) below.

## Actions (Services)

All actions are available under the `aprs_is` domain. The optional `from_call` field overrides which callsign transmits the packet; if omitted, the login callsign is used.

When sending as the login callsign, messages include a message number and are automatically retried (up to 6 times) until an ACK is received. When using a custom `from_call`, no message number is added and no retry occurs since ACKs would be addressed to a callsign we don't receive messages for.

### Transport and NOGATE fields

Every action accepts two optional routing fields:

| Field | Default | Description |
|---|---|---|
| `transport` | `auto` | Which transport to use for this packet |
| `nogate` | `false` | Append `NOGATE` to the AX.25 digipeater path — instructs IGates not to forward the RF packet to the internet. Only applies when transmitting via KISS TNC. |

**Transport values:**

| Value | Available on | Description |
|---|---|---|
| `auto` | All actions | Use the configured primary transport; fall back to the other if unavailable |
| `both` | All except `send_message` | Send simultaneously on APRS-IS and KISS TNC. NOGATE is forced on the RF copy when APRS-IS is connected, preventing IGates from re-injecting the packet back onto the internet feed. If APRS-IS is disconnected, NOGATE is not forced so IGates can pick up the RF copy |
| `aprs_is` | All actions | Always use APRS-IS; raise an error if unavailable or passcode is `-1` |
| `kiss_tnc` | All actions | Always use KISS TNC; raise an error if not configured or not connected |

`both` is intentionally excluded from `send_message` — APRS radios vary in how reliably they deduplicate messages with the same message ID arriving from two paths, and a duplicate delivery cannot be retracted once sent.

### `aprs_is.send_message`

Send a direct APRS message.

```yaml
action: aprs_is.send_message
data:
  to: "W1ABC-9"
  message: "Hello from HA!"
  from_call: "KE5YIM-1"   # optional
  transport: auto          # optional: auto, aprs_is, kiss_tnc
  nogate: false            # optional
```

### `aprs_is.send_bulletin`

Send a numbered or named APRS bulletin.

```yaml
action: aprs_is.send_bulletin
data:
  bulletin_id: "0"          # BLN0–BLN9, or a name up to 5 chars
  message: "Net tonight 7pm on 146.520"
  from_call: "KE5YIM-1"    # optional
  transport: both           # optional: auto, both, aprs_is, kiss_tnc
```

### `aprs_is.send_announcement`

Send an APRS announcement (BLN_A–BLN_Z).

```yaml
action: aprs_is.send_announcement
data:
  announcement_id: "A"
  message: "ARES activation"
  transport: both           # optional
```

### `aprs_is.send_wx_report`

Send an APRS weather report using raw values. All values must be in the specific units listed. Useful when calling from a template automation where you need to compute or transform values first.

```yaml
action: aprs_is.send_wx_report
data:
  temperature_f: "{{ states('sensor.outdoor_temp') | float }}"
  humidity: "{{ states('sensor.outdoor_humidity') | float }}"
  pressure_mb: "{{ states('sensor.pressure') | float }}"
  wind_speed_mph: 12.5
  wind_dir: 270
  wind_gust_mph: 18.0
  latitude: 32.345    # optional; defaults to HA home location
  longitude: -97.456  # optional; defaults to HA home location
  from_call: "KE5YIM-13"
  transport: both     # optional
```

### `aprs_is.send_wx_report_from_entities`

Send an APRS weather report by pointing directly at your Home Assistant sensor entities. Units are read from each sensor's `unit_of_measurement` attribute and converted automatically — use any °C/°F/K temperature sensor, any hPa/mb/inHg/PSI pressure sensor, any mph/km/h/m/s wind sensor, and mm or inch rain sensors.

```yaml
action: aprs_is.send_wx_report_from_entities
data:
  temperature_entity: sensor.outdoor_temperature
  humidity_entity: sensor.outdoor_humidity
  pressure_entity: sensor.outdoor_pressure
  wind_speed_entity: sensor.wind_speed
  wind_dir_entity: sensor.wind_direction
  wind_gust_entity: sensor.wind_gust
  rain_1h_entity: sensor.rain_last_hour
  rain_24h_entity: sensor.rain_last_24h
  rain_midnight_entity: sensor.rain_since_midnight
  luminosity_entity: sensor.solar_radiation
  latitude: 32.345    # optional; defaults to HA home location
  longitude: -97.456  # optional; defaults to HA home location
  from_call: "KE5YIM-13"   # optional
  transport: both           # optional
```

All fields are optional. Values from unavailable or non-numeric entities are left out of the packet, or sent as "no data" where the APRS format requires the field (such as wind).

### `aprs_is.send_position`

Send an APRS position report. Useful for publishing your HA location or any fixed/mobile station position to APRS-IS (and from there to RF via an IGate).

```yaml
action: aprs_is.send_position
data:
  latitude: 33.123
  longitude: -97.456
  symbol_table: "/"
  symbol_code: ">"          # > = car
  comment: "Home Assistant"
  speed_mph: 35.0           # optional
  course: 270               # optional, degrees
  altitude_ft: 650          # optional
  from_call: "KE5YIM-9"    # optional
  transport: both           # optional
```

Speed and course populate the APRS course/speed data extension. Speed is encoded as knots in the packet. If only one of speed/course is provided, the other defaults to 0.

### `aprs_is.send_object`

Create or update an APRS object on the map.

```yaml
action: aprs_is.send_object
data:
  object_name: "SHELTER1"
  latitude: 33.123
  longitude: -97.456
  symbol_table: "/"
  symbol_code: "h"
  comment: "Emergency shelter open"
  transport: both   # optional
```

### `aprs_is.delete_object`

Kill an APRS object (sends a killed-object packet).

```yaml
action: aprs_is.delete_object
data:
  object_name: "SHELTER1"
  transport: both   # optional
```

## HA Events

Every received packet fires a Home Assistant event you can use in automations:

| Event | Fired for |
|---|---|
| `aprs_is_packet_received` | Every packet |
| `aprs_is_position_received` | Position packets |
| `aprs_is_weather_received` | Weather packets |
| `aprs_is_message_received` | Direct messages |
| `aprs_is_bulletin_received` | Bulletins and announcements |
| `aprs_is_packet_sent` | Outbound packets |

Event data includes the full parsed packet from aprslib. Messages addressed to your login callsign also carry the [TOTP fields](#event-fields).

## Message authentication (TOTP)

Anyone can put any callsign in the "from" field of an APRS packet, so an automation can't trust `from` on its own. To authenticate a message, the sender adds the current 6-digit code from an authenticator app (Google Authenticator, Aegis, Authy, …) to the end of it:

```
porch light on 482913
```

The integration checks the code, marks it as used, and reports the result in the message event. Automations then check `totp_valid`.

### Setup

1. **Settings → Devices & services → APRS-IS → Configure → Message authentication (TOTP) → Add callsign.**
2. Enter the sender's callsign. The SSID is ignored: `KE5YIM`, `KE5YIM-7` and `KE5YIM-9` all share one secret.
3. Scan the QR code with the authenticator app (or type in the secret shown), then enter the code it displays to finish.

Enroll one callsign per person. Each person has their own secret, replay protection and lockout. Messages must be sent **to your login callsign**, over APRS-IS or the KISS TNC. The secret is shown only once. To replace a lost one, remove the callsign and add it again.

Secrets aren't stored with the integration's settings. They go in their own file, `.storage/aprs_is.<entry id>.totp`, which only the Home Assistant user can read (the same way Home Assistant stores its own login two-factor secrets). Home Assistant has no encrypted secret store, so protect your config directory and backups as usual.

### How codes are checked

- **3 minutes to send.** A code is accepted for 3 minutes after the app shows it, which leaves time to type it on a radio keypad. You can change this from 1 to 10 minutes under **Message authentication (TOTP) → Settings**. Shorter is safer (see [Security considerations](#security-considerations)). Home Assistant's clock must be correct (NTP).
- **Each code works once, and only newer codes work after it.** Once a code is accepted, that code and every older code for the same callsign are rejected as `replayed`. Wait for the app to show a new code before sending the next command. This survives restarts.
- **Radio retries are recognized.** A radio resends a message (same message number, same text) until it gets an ACK. Every copy is ACKed, but only the first copy is checked; the rest are reported as `duplicate`. A mistyped code that the radio retries counts as one failure. The same message received over both APRS-IS and the KISS TNC is a `duplicate` too, with or without a message number. Only an identical copy counts as a duplicate, so a fake message that reuses your next message number can't block your real one.
- **Lockout.** After 5 wrong codes in 15 minutes, every message from that callsign is rejected as `locked_out`. Each lockout in a row lasts longer: 15 minutes, then 1 hour, 4 hours, and 24 hours from then on. A valid code resets it back to 15 minutes. This survives restarts. To clear a lockout early, remove the callsign and add it again (which creates a new secret).
- **Warnings.** Home Assistant shows a notification titled *APRS TOTP warning* when a callsign gets locked out, and when a message arrives with a code that was already used. There is at most one warning per callsign, and a new one replaces the old.
- The code is checked before the event rate limit (APRS-IS options) is applied. If that limit drops the event, the code is still used up.

### Event fields

`aprs_is_message_received` (and `aprs_is_packet_received` for the same message) gets six extra top-level fields for messages to your login callsign:

| Field | Meaning |
|---|---|
| `totp_valid` | `true` only for the first copy of a correctly authenticated message with a code not used before. This is the one field to check. |
| `totp_status` | `valid`, `invalid` (wrong code), `replayed` (code already used, or older than one used), `duplicate` (radio retry, or copy over the other transport), `missing` (no code), `not_configured` (sender not enrolled), `locked_out` |
| `command` | Message text with the code removed, as sent, e.g. `Porch  Light on`. For senders who aren't enrolled, the full text. |
| `command_normalized` | `command` in lowercase with extra spaces removed, e.g. `porch light on`. Match on this to ignore case. |
| `base_callsign` | Sender without SSID, e.g. `KE5YIM` |
| `duplicate` | `true` for a radio retry or a copy over the other transport |

`parsed.message_text` is unchanged and still contains the code.

Example:

```json
{
  "entry_id": "01JX...",
  "raw": "KE5YIM-7>APRS,WIDE1-1,qAR,NOCALL-10::KE5YIM   :porch light on 482913{42",
  "from": "KE5YIM-7",
  "type": "message",
  "parsed": { "from": "KE5YIM-7", "addresse": "KE5YIM", "message_text": "porch light on 482913", "msgNo": "42", "...": "..." },
  "totp_valid": true,
  "totp_status": "valid",
  "command": "porch light on",
  "command_normalized": "porch light on",
  "base_callsign": "KE5YIM",
  "duplicate": false
}
```

If the radio didn't get the ACK and sends the message again, that copy arrives with `"totp_valid": false`, `"totp_status": "duplicate"`, `"duplicate": true`.

### Example automation

Matching `totp_valid: true` in the trigger is all the validation and dedup an automation needs: retries, copies and replays all have `totp_valid: false`, so the actions run once per command. Matching `command_normalized` in the trigger too means `Porch Light ON` and `porch light on` both work, with no template. Write the value in lowercase.

```yaml
triggers:
  - trigger: event
    event_type: aprs_is_message_received
    event_data:
      totp_valid: true                    # authenticated, first copy only
      command_normalized: porch light on  # any case or spacing
conditions:
  - condition: template
    value_template: "{{ trigger.event.data.base_callsign in ['KE5YIM', 'NOCALL'] }}"
actions:
  - action: light.turn_on
    target:
      entity_id: light.porch
  - action: aprs_is.send_message
    data:
      to: "{{ trigger.event.data.from }}"
      message: "porch light on"
mode: queued
```

### Blueprint

[![Open your Home Assistant instance and show the blueprint import dialog with this blueprint pre-filled.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fchrisbertsch%2Fha_aprs_is%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Faprs_is%2Faprs_totp_command.yaml)

The **APRS authenticated command (TOTP)** blueprint ([`blueprints/automation/aprs_is/aprs_totp_command.yaml`](blueprints/automation/aprs_is/aprs_totp_command.yaml)) builds the automation above from a form. Create one automation per command. Its inputs are:

- **Command**, e.g. `porch light on`. Case and extra spaces are ignored.
- **Allowed callsigns**: base callsigns allowed to send it. Leave empty to allow every enrolled callsign.
- **Actions** to run.
- **Send reply**, with **Reply text** (default `OK: {{ command }}`): an optional confirmation message sent back to the sender.

Your actions can use the variables `sender`, `base_callsign` and `command`.

### Security considerations

TOTP stops people who just put your callsign on a message. It doesn't make APRS private: messages, codes included, are sent in plain text, so anyone nearby on RF or watching APRS-IS can read them.

- **The code proves who sent a message, not what it says.** Anyone who hears your message before Home Assistant receives it can send their own command with your code, and Home Assistant will accept theirs first. The same applies if Home Assistant never receives your message (out of range, or the TNC or APRS-IS is down): anyone who heard it can use the code until it expires. This is the main reason to keep the window short. Signs that this happened:
  - your own message is rejected as `replayed`, and an *APRS TOTP warning* appears;
  - with the blueprint's reply turned on, you get `OK: <something you didn't send>`.
- **Use it for low-risk actions** such as lights, scenes or announcements. Don't use it for door locks, garage doors, alarms or anything that would be dangerous if a stranger ran it.
- **Guessing.** With the default 3-minute window, 8 codes are valid at any moment, so a single guess has about a 1 in 125,000 chance. Lockouts that grow up to 24 hours limit an attacker to a few guesses a day, which works out to roughly a 1–2% chance in a year of constant trying. You get a warning each time it locks.
- **Lockouts can be used against you.** Anyone can send wrong codes under your callsign to lock you out. The warning notification tells you when this happens.
- **Secrets on disk.** Secrets are in `.storage/aprs_is.<entry id>.totp`, readable only by the Home Assistant user, but not encrypted. Protect access to your config directory and keep backups encrypted (the default).
- **Rate limit.** If you've set an APRS-IS event rate limit, a flood of packets can make Home Assistant drop the event for your command after its code has already been used. Leave the limit at `0` (unlimited) if you rely on TOTP commands.
- **Always check `totp_valid`.** An automation that only checks `from` or `command` has no protection at all.

## APRS-IS Filter

The integration automatically builds a server-side filter to minimize incoming packet volume:

- `b/` — packets FROM your configured stations and weather stations
- `g/` — messages addressed TO your login callsign

The KISS TNC has no server-side filter. The integration applies the same logic locally: only packets FROM configured stations or messages addressed TO the login callsign are processed; all others are silently dropped.
