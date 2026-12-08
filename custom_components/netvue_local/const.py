DOMAIN = "netvue_local"
CONF_HOST = "host"
CONF_STREAM_URL = "stream_url"
CONF_STREAM_NAME = "stream_name"
DEFAULT_NAME = "Netvue Local"
UPDATE_INTERVAL = 30

CONF_TURN_ENABLED = "turn_enabled"
CONF_TURN_KEY_ID = "turn_key_id"
CONF_TURN_API_TOKEN = "turn_api_token"
CONF_TURN_CLEAR_TOKEN = "turn_clear_token"
GLOBAL_SETTINGS_DEFAULTS = {
    CONF_TURN_ENABLED: False,
    CONF_TURN_KEY_ID: "",
    CONF_TURN_API_TOKEN: "",
}
SETTINGS_STORAGE_KEY = f"{DOMAIN}.settings"

SETTINGS_PANEL_PATH = "netvue-settings"
