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

DEFAULT_GRID_IMPORT = "sensor.energyhome_electrical_power_from_grid"
DEFAULT_GRID_EXPORT = "sensor.energyhome_electrical_power_to_grid"
DEFAULT_NIKO_PEAK = "sensor.energyhome_electrical_monthly_peak_power_from_grid"
DEFAULT_MODBUS_PORT = 502
DEFAULT_SMA_UNIT = 3
DEFAULT_AMTRON_UNIT = 1
DEFAULT_SCAN_INTERVAL = 10
DEFAULT_STALE_TIMEOUT = 300
DEFAULT_MAIN_FUSE = 32

DEFAULT_PEAK_LIMIT_KW = 5.0
DEFAULT_PEAK_MARGIN_PCT = 5.0

SOURCE_GRID = "grid"
SOURCE_SMA = "sma"
SOURCE_APS = "apsystems"
SOURCE_AMTRON = "amtron"

STORAGE_VERSION = 1
