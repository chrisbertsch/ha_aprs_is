"""Constants for the APRS-IS integration."""

DOMAIN = "aprs_is"

# APRS-IS connection defaults
DEFAULT_HOST = "rotate.aprs.net"
DEFAULT_PORT = 14580
RECEIVE_ONLY_PASSCODE = -1

# Config entry keys
CONF_CALLSIGN = "callsign"
CONF_PASSCODE = "passcode"
CONF_HOST = "host"
CONF_PORT = "port"

# Options keys
CONF_STATIONS = "stations"
CONF_WEATHER_STATIONS = "weather_stations"
CONF_EVENT_RATE_LIMIT = "event_rate_limit"
CONF_BEACON_INTERVAL = "beacon_interval"
CONF_BEACON_COMMENT = "beacon_comment"
CONF_BEACON_SYMBOL = "beacon_symbol"
CONF_BEACON_TRANSPORT = "beacon_transport"
CONF_WX_BEACON_TRANSPORT = "wx_beacon_transport"

# WX beacon options
CONF_WX_BEACON_INTERVAL = "wx_beacon_interval"
CONF_WX_BEACON_FROM_CALL = "wx_beacon_from_call"
CONF_WX_BEACON_COMMENT = "wx_beacon_comment"
CONF_WX_BEACON_LATITUDE = "wx_beacon_latitude"
CONF_WX_BEACON_LONGITUDE = "wx_beacon_longitude"
CONF_WX_STALENESS_ENTITY = "wx_staleness_entity"
CONF_WX_STALENESS_MAX_AGE = "wx_staleness_max_age"
CONF_WX_ENT_TEMP = "wx_ent_temp"
CONF_WX_ENT_HUMIDITY = "wx_ent_humidity"
CONF_WX_ENT_PRESSURE = "wx_ent_pressure"
CONF_WX_ENT_WIND_SPEED = "wx_ent_wind_speed"
CONF_WX_ENT_WIND_DIR = "wx_ent_wind_dir"
CONF_WX_ENT_WIND_GUST = "wx_ent_wind_gust"
CONF_WX_ENT_RAIN_1H = "wx_ent_rain_1h"
CONF_WX_ENT_RAIN_24H = "wx_ent_rain_24h"
CONF_WX_ENT_RAIN_MIDNIGHT = "wx_ent_rain_midnight"
CONF_WX_ENT_LUMINOSITY = "wx_ent_luminosity"

# Per-station option keys
CONF_POSITION_TYPE = "position_type"

# Position type values
POSITION_TYPE_NONE = "none"
POSITION_TYPE_DEVICE_TRACKER = "device_tracker"
POSITION_TYPE_GEO_LOCATION = "geo_location"

# Defaults
DEFAULT_EVENT_RATE_LIMIT = 0  # 0 = unlimited
DEFAULT_BEACON_INTERVAL = 0  # 0 = disabled
DEFAULT_BEACON_COMMENT = "Home Assistant"
DEFAULT_BEACON_SYMBOL = "/-"  # house symbol (table /, code -)
DEFAULT_WX_BEACON_INTERVAL = 0  # 0 = disabled
DEFAULT_WX_STALENESS_MAX_AGE = 10  # minutes

# APRS-IS login banner
APRS_SOFTWARE_NAME = "homeassistant-aprs-is"
# The version sent with it is read from manifest.json at connect time.

# APRS destination / TOCALL — identifies this software to the network.
# APZ prefix = experimental/unregistered per the APRS spec.
# Intent: register a permanent TOCALL via aprs.org/aprs11/tocalls.txt.
APRS_TOCALL = "APZHA"

# HA event names
EVENT_PACKET_RECEIVED = f"{DOMAIN}_packet_received"
EVENT_POSITION_RECEIVED = f"{DOMAIN}_position_received"
EVENT_WEATHER_RECEIVED = f"{DOMAIN}_weather_received"
EVENT_MESSAGE_RECEIVED = f"{DOMAIN}_message_received"
EVENT_BULLETIN_RECEIVED = f"{DOMAIN}_bulletin_received"
EVENT_PACKET_SENT = f"{DOMAIN}_packet_sent"

# aprslib packet format values
PACKET_TYPE_POSITION = "position"
PACKET_TYPE_WEATHER = "wx"
PACKET_TYPE_MESSAGE = "message"
PACKET_TYPE_OBJECT = "object"
PACKET_TYPE_STATUS = "status"
PACKET_TYPE_BULLETIN = "bulletin"

# KISS TNC options
CONF_KISS_HOST    = "kiss_host"
CONF_KISS_PORT    = "kiss_port"
CONF_KISS_RF_PATH = "kiss_rf_path"
CONF_KISS_CONNECTION = "kiss_connection"
# "serial_port" (not "kiss_serial_port") so HA's serial port list attributes the
# port to this integration: homeassistant.components.usb.consumers looks for it.
CONF_KISS_SERIAL_PORT = "serial_port"
CONF_KISS_BAUDRATE = "kiss_baudrate"
CONF_TX_PRIMARY   = "tx_primary"

TX_PRIMARY_APRS_IS = "aprs_is"
TX_PRIMARY_KISS    = "kiss_tnc"

KISS_CONNECTION_NONE   = "none"
KISS_CONNECTION_TCP    = "tcp"
KISS_CONNECTION_SERIAL = "serial"

DEFAULT_KISS_PORT    = 8001
DEFAULT_KISS_BAUDRATE = 9600
KISS_BAUDRATES = (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200)
DEFAULT_KISS_RF_PATH = "WIDE1-1,WIDE2-1"
DEFAULT_TX_PRIMARY   = TX_PRIMARY_APRS_IS

# Per-service-call transport override
CONF_TRANSPORT = "transport"
CONF_NOGATE    = "nogate"
TRANSPORT_AUTO = "auto"
TRANSPORT_BOTH = "both"

# HA service/action names
SERVICE_SEND_MESSAGE = "send_message"
SERVICE_SEND_BULLETIN = "send_bulletin"
SERVICE_SEND_ANNOUNCEMENT = "send_announcement"
SERVICE_SEND_WX_REPORT = "send_wx_report"
SERVICE_SEND_OBJECT = "send_object"
SERVICE_DELETE_OBJECT = "delete_object"
SERVICE_SEND_POSITION = "send_position"
SERVICE_SEND_WX_FROM_ENTITIES = "send_wx_report_from_entities"

# TOTP message authentication (RFC 6238). Secrets and replay/lockout state live
# in a private Store (see totp.py), never in entry.options.
TOTP_STORAGE_VERSION = 1
TOTP_STEP = 30            # seconds per code (authenticator app default)
TOTP_DIGITS = 6
TOTP_FUTURE_STEPS = 1     # clock skew allowance
TOTP_MAX_FAILURES = 5     # invalid codes within TOTP_FAILURE_WINDOW before lockout
TOTP_FAILURE_WINDOW = 900
# Each lockout in a row lasts longer; a valid code resets to the first.
TOTP_LOCKOUT_DURATIONS = (900, 3600, 14400, 86400)  # 15 min, 1 h, 4 h, 24 h
# How long after the app shows a code it is still accepted (time to key it into
# a radio). Shorter is safer: an overheard code that HA missed stays usable for
# this long.
CONF_TOTP_WINDOW = "totp_window"
DEFAULT_TOTP_WINDOW = 3   # minutes
TOTP_WINDOW_MIN = 1
TOTP_WINDOW_MAX = 10
TOTP_ISSUER = "APRS-IS HA"

TOTP_STATUS_VALID = "valid"
TOTP_STATUS_INVALID = "invalid"
TOTP_STATUS_REPLAYED = "replayed"
TOTP_STATUS_DUPLICATE = "duplicate"
TOTP_STATUS_MISSING = "missing"
TOTP_STATUS_NOT_CONFIGURED = "not_configured"
TOTP_STATUS_LOCKED_OUT = "locked_out"
