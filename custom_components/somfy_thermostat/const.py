"""Constants for the Somfy Connected Thermostat integration."""

from __future__ import annotations

from datetime import timedelta

DOMAIN = "somfy_thermostat"
NAME = "Somfy Connected Thermostat"
MANUFACTURER = "Somfy"

PLATFORMS = ["climate", "sensor"]

# Config entry keys
CONF_MODE = "mode"
CONF_HOST = "host"
CONF_TOKEN = "token"
CONF_VERIFY_SSL = "verify_ssl"
CONF_VENDOR_ID = "vendor_id"

MODE_CLOUD = "cloud"
MODE_LOCAL = "local"
MODES = [MODE_CLOUD, MODE_LOCAL]

# Options
CONF_SCAN_INTERVAL = "scan_interval"
DEFAULT_SCAN_INTERVAL = 60
MIN_SCAN_INTERVAL = 30
MAX_SCAN_INTERVAL = 600

# Coordinator
DEFAULT_UPDATE_INTERVAL = timedelta(seconds=DEFAULT_SCAN_INTERVAL)

# Entity / climate constants
MIN_TEMP = 7.0
MAX_TEMP = 30.0
TEMP_STEP = 0.5

PRESET_FREEZE = "freeze"
PRESET_GEOFENCING = "geofencing"
PRESET_MANUAL = "manual"

PRESET_MODES = [
    "none",
    "home",
    "away",
    "sleep",
    PRESET_FREEZE,
    PRESET_GEOFENCING,
]

# Cloud (Somfy Thermostat mobile app) API
CLOUD_TOKEN_URL = "https://accounts.somfy.com/oauth/oauth/v2/token"
CLOUD_API_URL = "https://th1.somfy.com/rest-api"
CLOUD_USER_AGENT = "okhttp/4.9.0"

# Header sent by the official app on every non-SSO request. The API rejects
# some operations (notably reading thermostat data) without it.
CLOUD_TECHNICAL_ORIGIN_ID = "[+6C`g+G/Y\\*?KNAhjtf`~CNhr:62X}3"

# The app registers the phone as a "smartphone" before reading a thermostat.
# The vendor id is normally Android's Settings.Secure.ANDROID_ID (16 hex
# characters); Home Assistant registers its own stable id instead.
CLOUD_SMARTPHONE_NAME = "Home Assistant"
CLOUD_PHONE_TYPE = 0

# Credentials used by the official "Thermostat Connecté Somfy" mobile app.
# They identify the app, not the user. The user's own account credentials are
# entered in the config flow and are never shared.
CLOUD_CLIENT_ID = (
    "1e2d830f-4c65-11e7-bd0c-02dd59bd3041_"
    "5n78r5nnwaw4wc0kskkg0csogkk8cwocswg84c0gowcgossogw"
)
CLOUD_CLIENT_SECRET = "4txucwsv29a8o0co8s8kw8ggswkks8ossccockgcckokw8ck00"

# Local (Overkiz / TaHoma) API
LOCAL_API_PATH = "/enduser-mobile-web/1/enduserAPI"
LOCAL_DEFAULT_PORT = 8443
LOCAL_TIMEOUT = 30

# Marqueurs d'identification des thermostats
CLOUD_THERMOSTAT_MODEL = "Thermostat Connecté V2"
