"""Constants for Energiebeheer."""

DOMAIN = "energiebeheer"

CONF_GRID_IMPORT = "grid_import_entity"
CONF_GRID_EXPORT = "grid_export_entity"
CONF_NIKO_PEAK = "niko_peak_entity"
CONF_SMA_HOST = "sma_host"
CONF_SMA_PORT = "sma_port"
CONF_SMA_UNIT = "sma_unit"
CONF_APS_HOST = "aps_host"
CONF_AMTRON_HOST = "amtron_host"
CONF_AMTRON_PORT = "amtron_port"
CONF_AMTRON_UNIT = "amtron_unit"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_STALE_TIMEOUT = "stale_timeout"
CONF_MAIN_FUSE = "main_fuse_a"
CONF_WEATHER = "weather_entity"
CONF_SMA_PEAK = "sma_peak_w"
CONF_APS_PEAK = "aps_peak_w"
CONF_PV_TILT = "pv_tilt"
CONF_PV_AZIMUTH = "pv_azimuth"
CONF_NIKO_EXCLUDE = "niko_exclude"
CONF_EEBUS_HOST = "eebus_host"
CONF_EEBUS_PORT = "eebus_port"
CONF_EEBUS_SKI = "eebus_ski"

DEFAULT_GRID_IMPORT = "sensor.energyhome_electrical_power_from_grid"
DEFAULT_GRID_EXPORT = "sensor.energyhome_electrical_power_to_grid"
DEFAULT_NIKO_PEAK = "sensor.energyhome_electrical_monthly_peak_power_from_grid"
DEFAULT_MODBUS_PORT = 502
DEFAULT_SMA_UNIT = 3
DEFAULT_AMTRON_UNIT = 1
DEFAULT_SCAN_INTERVAL = 10
DEFAULT_STALE_TIMEOUT = 300
DEFAULT_MAIN_FUSE = 32
DEFAULT_SMA_PEAK = 4000
DEFAULT_APS_PEAK = 800
DEFAULT_PV_TILT = 35
DEFAULT_PV_AZIMUTH = 180
DEFAULT_EEBUS_PORT = 12480

NIKO_PLATFORM = "nhc2"
WEATHER_PLATFORM = "irm_kmi"

DEFAULT_PEAK_LIMIT_KW = 5.0
DEFAULT_PEAK_MARGIN_PCT = 5.0

# Frank login result, kept in entry.data only (never the password).
CONF_FRANK_EMAIL = "frank_email"
CONF_FRANK_PASSWORD = "frank_password"
DATA_FRANK_AUTH = "frank_auth_token"
DATA_FRANK_REFRESH = "frank_refresh_token"
DATA_FRANK_SITE = "frank_site"

PRICE_REFRESH = 1800  # s
PRICE_RETRY = 600  # s, while tomorrow's prices are still missing after 13:00
FORECAST_REFRESH = 1800  # s
CHARGER_KEEPALIVE = 30  # s, rewrite the current limit even if unchanged
# Charger current when the connection to energiebeheer is lost (FS-08). Even 6 A on 3 phases is 4.1 kW.
CHARGER_SAFE_CURRENT = 0  # A
SAVE_INTERVAL = 60  # s, state (monthly peak!) must survive a power cut, not only a clean stop
CHARGE_EFFICIENCY = 0.9  # AC charging: ~10 % more from the grid than the car's consumption shows
DISHWASHER_HOURS = 4.0  # Siemens Eco 50 °C
DISHWASHER_PRICED_HOURS = 3.0  # heating happens here; drying uses hardly any power
WASHER_HOURS = 2.0  # timer counts down to the end of the programme

NIKO_OFF = "off"
NIKO_AUTO = "auto"
NIKO_MODES = [NIKO_OFF, NIKO_AUTO]

# Warm water (5.8): strategy for the automatic DHW charges
SWW_OFF = "uit"
SWW_ADAPTIVE = "adaptief"
SWW_NIGHTLY = "elke_nacht"
SWW_STRATEGIES = [SWW_OFF, SWW_ADAPTIVE, SWW_NIGHTLY]
NIKO_STATE_OFF = "uit"
NIKO_STATE_WAIT = "wacht"
NIKO_STATE_ACTIVE = "actief"
NIKO_STATES = [NIKO_STATE_OFF, NIKO_STATE_WAIT, NIKO_STATE_ACTIVE]

PRICE_SOURCE_CUSTOMER = "klant"
PRICE_SOURCE_PUBLIC = "publiek"

SOURCE_GRID = "grid"
SOURCE_SMA = "sma"
SOURCE_APS = "apsystems"
SOURCE_AMTRON = "amtron"
SOURCE_VAILLANT = "vaillant"

STORAGE_VERSION = 1

# EEBUS (5.7): own certificate, kept across reloads so the trust in the myVAILLANT app stays valid.
EEBUS_STORAGE_KEY = f"{DOMAIN}.eebus"
EEBUS_LOCAL_PORT = 4712
