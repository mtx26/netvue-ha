"""Offer each Netvue camera to Frigate once, after Frigate's "Add Camera" wizard.

Frigate is reached at the URL of its Home Assistant integration. A camera whose
bridge stream Frigate already reads, under any name, is not added again, and a
camera is offered only once: one removed from Frigate later does not come back.

A camera's bridge stream, named when the camera is added, never changes,
whatever its address or name. The camera's name in Frigate, given or found, is
kept to match Frigate's alerts, and found again by its bridge stream each time
Frigate starts, in case the camera was renamed there. Frigate shows each camera it reads
under its name in Home Assistant (its friendly name): the Frigate name, which its
recordings and entities use, stays. A camera Frigate refuses has a repair until
it is offered: the user must act.

Frigate's AI checks the objects chosen for the alerts, else all those Frigate
tracks on the Netvue cameras: they are described with Netvue Local's prompt, and
each one's verdict is required in the JSON answer of the Gemini provider of the
descriptions. These AI settings are Frigate's global ones. The alerts give
Frigate the AI's verdict on an object as its sub label. Nothing else is changed
in Frigate.
"""

import asyncio
from collections.abc import Awaitable, Callable
import logging
from urllib.parse import quote, urlsplit

from aiohttp import ClientError
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import slugify

from .const import CONF_ALERT_OBJECTS, CONF_STREAM_NAME, DOMAIN
from .coordinator import camera_name
from .rtsp import stream_url_from_name

_LOGGER = logging.getLogger(__name__)

FRIGATE_DOMAIN = "frigate"
REQUEST_TIMEOUT = 10
# Frigate says it is online before its API answers (HTTP 500 meanwhile).
STARTUP_ATTEMPTS = 6
STARTUP_RETRY_DELAY = 10
# Camera subentry data: the camera was added to Frigate or found there, and its
# name in Frigate.
CONF_FRIGATE_OFFERED = "frigate_offered"
CONF_FRIGATE_CAMERA = "frigate_camera"
# Repair of a camera Frigate refused, followed by "_" and the camera subentry id.
ISSUE_FRIGATE_REFUSED = "frigate_refused"


class FrigateError(Exception):
    """Frigate refused or answered unexpectedly."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def frigate_name(camera: ConfigSubentry) -> str:
    """Name of the camera in Frigate: kept when offered, else `Entrée` → `entree`."""
    return (camera.data.get(CONF_FRIGATE_CAMERA) or slugify(camera.title)
            or camera.data[CONF_STREAM_NAME])


# Objects Frigate tracks on the cameras it gets, offered for the phone alerts.
TRACKED_OBJECTS = ["person", "car", "dog", "cat"]
# The AI's JSON answer (docs/frigate.md): first, for each object it checks, a
# boolean field named after the object's label, its verdict (alerts.py).
AI_FIELDS = {
    "delivery": {"type": "boolean", "description": "Livreur ou facteur avec colis ou courrier."},
    "description": {"type": "string", "description": "La phrase demandée, en français."},
}
# The AI's prompt (objects.genai.prompt), tuned on the real cameras for people
# (findings/phase76-ia-sortie-structuree.md). Frigate puts the described
# object's label in place of {label}: other braces must be doubled.
PROMPT_START = (
    "Un détecteur automatique a signalé : {label}, sur ces images d'une caméra de "
    "surveillance de maison, dans l'ordre chronologique. Il se trompe parfois : reflets, "
    "brouillard, pluie, phares ou autre objet.")
# Each object checked has a line, its verdict.
OBJECT_NAMES = {"person": "une vraie personne", "car": "une vraie voiture",
                "dog": "un vrai chien", "cat": "un vrai chat"}
PROMPT_VERDICT = ("{label} : true si {name} est visible sur au moins une image, même floue ou "
                  "blanchie par l'éclairage infrarouge de nuit ; sinon false{end}.")
PERSON_VERDICT_END = (", même si une voiture, un tas de bois, un sac ou un autre objet "
                      "occupe l'image")
PROMPT_DELIVERY = (
    "delivery : true seulement si un livreur ou un facteur apporte ou dépose un colis ou du "
    "courrier : tenue, gilet ou logo de transporteur, camionnette de livraison, colis déposé "
    "devant la porte, courrier mis dans la boîte aux lettres. Quelqu'un de la maison qui "
    "porte un carton ou charge sa voiture n'est pas une livraison. En cas de doute, false.")
PROMPT_DESCRIPTION = ("description : une phrase courte en français (moins de 120 caractères) "
                      "qui dit ce que fait l'objet signalé.")
PROMPT_PERSON_DESCRIPTION = (
    "Pour une personne : son geste principal, ce qu'elle porte ou manipule, nommé précisément "
    "s'il est reconnaissable (bûches, seau, carton…), l'animal qui l'accompagne, le véhicule "
    "qu'elle utilise. Dis « une personne » ou « des personnes », sans deviner le genre ni "
    "décrire les vêtements. Ne mentionne un élément du décor (voiture garée, serre, abri) "
    "que si elle s'en sert, et rien de ce qui est absent.")
PROMPT_END = ("N'invente rien : si un geste n'est pas clair, décris ce qui se voit. Si le champ "
              "de l'objet signalé ({label}) est false, dis en quelques mots ce qui a trompé "
              "le détecteur.")
# The camera's clock (top left) and logo (top right) change the image every
# second; without masks, Frigate takes them for motion.
MOTION_MASKS = {
    "timestamp": {"friendly_name": "Timestamp", "coordinates": "0.02,0.02,0.37,0.02,0.37,0.13,0.02,0.13"},
    "logo": {"friendly_name": "Netvue logo", "coordinates": "0.8,0.02,0.98,0.02,0.98,0.13,0.8,0.13"},
}


def frigate_camera(title: str, name: str, stream_url: str) -> dict:
    # Detection on the bridge's SD sub-stream (640×360), recording of the HD stream.
    # shortcut: assumes the sub-stream is on (NETVUE_SUB_STREAM unset), edit the
    # camera in Frigate otherwise.
    camera = {
        "enabled": True,
        "ffmpeg": {
            "inputs": [
                {"path": f"{stream_url}_sd", "roles": ["detect"]},
                {"path": stream_url, "roles": ["record"]},
            ],
            "output_args": {"record": "preset-record-generic-audio-copy"},
        },
        "detect": {"width": 640, "height": 360, "fps": 5},
        "objects": {"track": TRACKED_OBJECTS},
        "motion": {"mask": MOTION_MASKS},
    }
    if title != name:
        camera["friendly_name"] = title
    return camera


def go2rtc_sources(name: str, stream_url: str) -> list[str]:
    # The wizard's recipe for two-way cameras: the microphone opens its own
    # connection (go2rtc 1.9.14 cannot add it to a playing one), and WebRTC
    # needs the camera's AAC as Opus.
    return [f"{stream_url}#backchannel=0", stream_url, f"ffmpeg:{name}#audio=opus"]


def _bridge_path(source) -> str | None:
    """Path of a source on the bridge's RTSP port, whatever host or options it uses."""
    if not isinstance(source, str):
        return None
    try:
        url = urlsplit(source.removeprefix("ffmpeg:").split("#")[0])
        port = url.port
    except ValueError:
        return None
    return url.path if url.scheme == "rtsp" and port == 8554 else None


def _camera_reading(config: dict, stream_name: str) -> str | None:
    """Name of the Frigate camera that reads the bridge stream, None if none does."""
    paths = {f"/{stream_name}", f"/{stream_name}_sd"}
    for name, camera in (config.get("cameras") or {}).items():
        if any(_bridge_path(item.get("path")) in paths
               for item in camera.get("ffmpeg", {}).get("inputs", [])):
            return name
    # shortcut: a go2rtc stream stands for the camera of the same name, as
    # Frigate names a camera's live stream.
    for name, stream in ((config.get("go2rtc") or {}).get("streams") or {}).items():
        if any(_bridge_path(source) in paths
               for source in (stream if isinstance(stream, list) else [stream])):
            return name
    return None


async def async_add_to_frigate(
    hass: HomeAssistant, entry: ConfigEntry, cameras: list[ConfigSubentry]
) -> None:
    """Add to Frigate, if installed, the cameras not offered yet, one at a time."""
    cameras = [camera for camera in cameras if not camera.data.get(CONF_FRIGATE_OFFERED)]
    frigate = _frigate_entry(hass)
    # The repairs of cameras neither refused again nor left untried go: offered,
    # removed, or without Frigate.
    with ir.async_refresh_issues(hass, DOMAIN, issue_id_pattern=f"{ISSUE_FRIGATE_REFUSED}_",
                                 config_entry_id=entry.entry_id):
        if not cameras or frigate is None:
            return
        request = _requester(hass, frigate)
        # Each camera starts from Frigate's configuration as the previous one left it.
        added = [await _async_add_camera(hass, entry, camera, request) for camera in cameras]
    if any(added):
        # The Frigate integration creates the entities of the new cameras on reload.
        hass.config_entries.async_schedule_reload(frigate.entry_id)


async def _async_add_camera(
    hass: HomeAssistant, entry: ConfigEntry, camera: ConfigSubentry,
    request: Callable[..., Awaitable[dict]],
) -> bool:
    """Add the camera unless Frigate reads its stream; True if Frigate got a new camera."""
    stream_name = camera.data[CONF_STREAM_NAME]
    stream_url = stream_url_from_name(stream_name)
    name = frigate_name(camera)
    created = False

    def offered(in_frigate: str) -> None:
        _remember(hass, entry, camera, {CONF_FRIGATE_OFFERED: True,
                                        CONF_FRIGATE_CAMERA: in_frigate})

    try:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            config = await request("GET", "config")
            if (reading := _camera_reading(config, stream_name)) is not None:
                offered(reading)
                return False
            streams = (config.get("go2rtc") or {}).get("streams") or {}
            if name in (config.get("cameras") or {}) or name in streams:
                raise FrigateError(f"a Frigate camera or go2rtc stream is already named {name}")
            # The wizard's calls: the camera starts at once; go2rtc gets its first
            # source now and all of them at Frigate's next restart.
            await request("PUT", "config/set", json={
                "requires_restart": 1,
                "update_topic": f"config/cameras/{name}/add",
                "config_data": {"cameras": {name: frigate_camera(camera.title, name, stream_url)}},
            })
            created = True
            sources = go2rtc_sources(name, stream_url)
            await request("PUT", "config/set", json={
                "requires_restart": 0,
                "config_data": {"go2rtc": {"streams": {name: sources}}},
            })
            await request("PUT", f"go2rtc/streams/{name}", params={"src": sources[0]})
    except (ClientError, TimeoutError, ValueError, FrigateError) as exc:
        if created:
            _LOGGER.warning(
                "Camera %s was added to Frigate as %s, but not its go2rtc stream (%s); "
                "add the stream in Frigate's configuration", camera.title, name, exc,
            )
        else:
            # Frigate's internal port needs no login; its authenticated port is refused.
            _LOGGER.warning(
                "Camera %s was not added to Frigate (%s); add it with Frigate's camera wizard",
                camera.title, exc,
            )
            issue_id = f"{ISSUE_FRIGATE_REFUSED}_{camera.subentry_id}"
            if isinstance(exc, FrigateError) and (exc.status or 0) < 500:
                ir.async_create_issue(
                    hass, DOMAIN, issue_id, config_entry_id=entry.entry_id, is_fixable=False,
                    severity=ir.IssueSeverity.WARNING, translation_key=ISSUE_FRIGATE_REFUSED,
                    translation_placeholders={"camera": camera.title, "error": str(exc)})
            else:
                # Starting or unreachable, Frigate tells nothing: tried again at the next load.
                ir.async_keep_issue(hass, DOMAIN, issue_id)
            return False
    else:
        _LOGGER.info("Camera %s added to Frigate as %s", camera.title, name)
    offered(name)
    return True


async def async_sync_frigate(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Find each camera offered to Frigate again by its bridge stream, under a new name
    or one not stored yet, then show it in Frigate under its name in Home Assistant,
    and give Frigate's AI the objects to check."""
    if (frigate := _frigate_entry(hass)) is None:
        return
    request = _requester(hass, frigate)
    for attempt in range(1, STARTUP_ATTEMPTS + 1):
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                config = await request("GET", "config")
            break
        except (ClientError, TimeoutError, ValueError, FrigateError) as exc:
            if attempt == STARTUP_ATTEMPTS:
                _LOGGER.warning("Frigate's camera names and AI were not checked (%s)", exc)
                return
            await asyncio.sleep(STARTUP_RETRY_DELAY)
    names = {}
    for camera in list(entry.subentries.values()):
        if not camera.data.get(CONF_FRIGATE_OFFERED):
            continue
        reading = _camera_reading(config, camera.data[CONF_STREAM_NAME])
        if reading is None:
            continue
        if reading != camera.data.get(CONF_FRIGATE_CAMERA):
            _LOGGER.info("Camera %s is now %s in Frigate", camera.title, reading)
            _remember(hass, entry, camera, {CONF_FRIGATE_CAMERA: reading})
        # Found by a go2rtc stream alone, the camera has no settings to change.
        if (settings := (config.get("cameras") or {}).get(reading)) is None:
            continue
        # As Frigate shows a camera without a friendly name: `front_door` → "Front Door".
        shown = settings.get("friendly_name") or reading.replace("_", " ").title()
        if (name := camera_name(hass, entry, camera.subentry_id, camera.title)) != shown:
            names[reading] = {"friendly_name": name}
    if names:
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                # Applied at once, without restarting Frigate.
                await request("PUT", "config/set", json={
                    "requires_restart": 0, "config_data": {"cameras": names}})
        except (ClientError, TimeoutError, ValueError, FrigateError) as exc:
            _LOGGER.warning("Frigate did not take the cameras' new names (%s)", exc)
    try:
        for update in _ai_updates(entry, config):
            async with asyncio.timeout(REQUEST_TIMEOUT):
                # Applied at once: Frigate reloads its AI provider, then the cameras'
                # objects to describe.
                await request("PUT", "config/set", json=update)
    except (ClientError, TimeoutError, ValueError, FrigateError) as exc:
        _LOGGER.warning("Frigate's AI did not take the objects to check (%s)", exc)


def _ai_updates(entry: ConfigEntry, config: dict) -> list[dict]:
    """The config/set calls giving Frigate's AI the objects to check, with Netvue
    Local's prompt in place of any other; none if it has them, if no Netvue camera
    has its objects described, or without a Gemini provider for the descriptions
    alone (the JSON answer is a Gemini option, applied to all its requests)."""
    # Frigate 0.17 has a single provider, not one per name.
    name, provider = next(((name, provider) for name, provider in (config.get("genai") or {}).items()
                           if isinstance(provider, dict)
                           and "descriptions" in (provider.get("roles") or [])), (None, {}))
    cameras = config.get("cameras") or {}
    netvue = [cameras[frigate_name(camera)] for camera in entry.subentries.values()
              if frigate_name(camera) in cameras]
    labels = entry.options.get(CONF_ALERT_OBJECTS) or list(dict.fromkeys(
        label for camera in netvue for label in camera.get("objects", {}).get("track", [])))
    if provider.get("provider") != "gemini" or not labels or not any(
            camera.get("objects", {}).get("genai", {}).get("enabled") for camera in netvue):
        return []
    if "chat" in provider["roles"] or any(
            camera.get("review", {}).get("genai", {}).get("enabled") for camera in cameras.values()):
        _LOGGER.warning("Frigate's AI is left as it is: its Gemini provider for the descriptions "
                        "also serves Frigate's chat or review summaries, which its JSON answer "
                        "would break")
        return []
    fields = [*labels, *AI_FIELDS]
    schema = {"type": "object", "properties": {**{label: {
        "type": "boolean", "description": f"{_object_name(label).capitalize()} est visible."}
        for label in labels}, **AI_FIELDS}, "required": fields, "propertyOrdering": fields}
    prompt = _prompt(labels)
    options = provider.get("runtime_options") or {}
    genai = (config.get("objects") or {}).get("genai") or {}
    updates = []
    if options.get("response_json_schema") != schema or (
            options.get("response_mime_type") != "application/json"):
        updates.append({"requires_restart": 0, "update_topic": "config/genai", "config_data": {
            "genai": {name: {"runtime_options": {
                "response_mime_type": "application/json",
                "response_json_schema": _replacing(options.get("response_json_schema"), schema),
            }}}}})
    if (genai.get("objects"), genai.get("prompt")) != (labels, prompt) or genai.get(
            "object_prompts"):
        settings = {"objects": labels, "prompt": prompt}
        if genai.get("object_prompts"):
            # Frigate would take an object's own prompt instead.
            settings["object_prompts"] = None
        # Frigate 0.18.4 publishes nothing to the cameras for "object_genai" from its
        # API: they get their whole objects settings, as Frigate's own editor does.
        updates.append({"requires_restart": 0, "update_topic": "config/cameras/*/objects",
                        "config_data": {"objects": {"genai": settings}}})
    return updates


def _replacing(before: object, after: dict) -> dict:
    """after, with None for each key of before it lacks, at any depth: config/set
    merges dictionaries, and None removes a key."""
    if not isinstance(before, dict):
        return after
    return {**{key: None for key in before if key not in after},
            **{key: _replacing(before.get(key), value) if isinstance(value, dict) else value
               for key, value in after.items()}}


def _object_name(label: str) -> str:
    return OBJECT_NAMES.get(label) or f"un vrai objet « {label} »"


def _prompt(labels: list[str]) -> str:
    """The AI's prompt for the objects checked, in the order of their fields."""
    verdicts = [PROMPT_VERDICT.format(
        label=label, name=_object_name(label), end=PERSON_VERDICT_END if label == "person" else ""
    ).replace("{", "{{").replace("}", "}}") for label in labels]
    description = [PROMPT_DESCRIPTION,
                   *([PROMPT_PERSON_DESCRIPTION] if "person" in labels else []), PROMPT_END]
    return "\n".join([PROMPT_START, *verdicts, PROMPT_DELIVERY, " ".join(description)])


async def async_set_sub_label(hass: HomeAssistant, object_id: str, sub_label: str) -> None:
    """Set the sub label of a Frigate object, tracked or ended; "" removes it."""
    if (frigate := _frigate_entry(hass)) is None:
        return
    # The id comes from MQTT: kept one path segment, it reaches no other route.
    path = f"events/{quote(object_id, safe='')}/sub_label"
    try:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            await _requester(hass, frigate)("POST", path, json={"subLabel": sub_label})
    except (ClientError, TimeoutError, ValueError, FrigateError) as exc:
        _LOGGER.warning("Frigate did not take the sub label of object %s (%s)", object_id, exc)


@callback
def async_listen_renames(hass: HomeAssistant, entry: ConfigEntry) -> CALLBACK_TYPE:
    """Give Frigate the new name of a camera renamed on its device page."""

    @callback
    def device_updated(event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        if (event.data["action"] == "update" and "name_by_user" in event.data["changes"]
                and (device := dr.async_get(hass).async_get(event.data["device_id"]))
                and any((DOMAIN, camera_id) in device.identifiers
                        for camera_id in entry.subentries)):
            entry.async_create_background_task(
                hass, async_sync_frigate(hass, entry), f"{DOMAIN}_frigate_sync")

    return hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, device_updated)


def _frigate_entry(hass: HomeAssistant) -> ConfigEntry | None:
    # shortcut: with several Frigate servers, only the first one gets the cameras.
    frigate = next(iter(hass.config_entries.async_entries(
        FRIGATE_DOMAIN, include_ignore=False, include_disabled=False)), None)
    return frigate if frigate and frigate.data.get("url") else None


def _requester(hass: HomeAssistant, frigate: ConfigEntry) -> Callable[..., Awaitable[dict]]:
    """Frigate API calls at the URL of its integration, returning the JSON object."""
    url = str(frigate.data["url"]).rstrip("/")
    session = async_get_clientsession(hass)

    async def request(method: str, path: str, **kwargs) -> dict:
        # Frigate's nginx keeps its GET answers 5 s: the configuration read must be
        # the one Netvue Local just wrote.
        async with session.request(method, f"{url}/api/{path}",
                                   headers={"X-Cache-Bypass": "1"}, **kwargs) as response:
            if response.status != 200:
                raise FrigateError(f"{method} /api/{path}: HTTP {response.status}",
                                   response.status)
            data = await response.json(content_type=None)
            if not isinstance(data, dict):
                raise FrigateError(f"{method} /api/{path}: invalid response")
            return data

    return request


def _remember(hass: HomeAssistant, entry: ConfigEntry, camera: ConfigSubentry,
              data: dict) -> None:
    """Store Frigate data on the camera, unless it was removed meanwhile."""
    if (current := entry.subentries.get(camera.subentry_id)) is not None:
        hass.config_entries.async_update_subentry(
            entry, current, data={**current.data, **data})
