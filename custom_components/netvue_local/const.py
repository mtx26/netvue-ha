DOMAIN = "netvue_local"
BRIDGE_TITLE = "Netvue Bridge"
# Config subentry type of a camera, and its data.
SUBENTRY_CAMERA = "camera"
CONF_HOST = "host"
# Bridge stream, named when the camera is added after its serial number (its
# address if unknown), then kept whatever the address or name.
CONF_STREAM_NAME = "stream_name"
# Serial number the bridge reads from the camera: the camera's identity when its
# address changes.
CONF_SERIAL = "serial_number"
# Video quality the bridge asks the camera for: HD, or SD alone for a weak
# Wi-Fi link (one 360p session for every stream).
CONF_QUALITY = "quality"
QUALITY_HD = "hd"
QUALITY_SD = "sd"
# Bridge entry data; TURN is on when both are set.
CONF_TURN_KEY_ID = "turn_key_id"
CONF_TURN_API_TOKEN = "turn_api_token"
UPDATE_INTERVAL = 30
# Bridge option: Frigate labels alerted, of any review severity, and checked by
# Frigate's AI; empty or absent means no filter.
CONF_ALERT_OBJECTS = "alert_objects"
