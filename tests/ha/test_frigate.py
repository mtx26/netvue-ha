"""Adding Netvue cameras to Frigate, against a fake Frigate API."""

from types import MappingProxyType
from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.config_entries import ConfigSubentry
from homeassistant.helpers import device_registry as dr, issue_registry as ir

from custom_components.netvue_local import frigate
from custom_components.netvue_local.alerts import alert_notification
from custom_components.netvue_local.frigate import (
    async_add_to_frigate, async_set_sub_label, async_sync_frigate)
from harness import STREAM_NAME, HassTestCase
from test_alerts import review
from test_integration import _translated

STREAM_URL = f"rtsp://127.0.0.1:8554/{STREAM_NAME}"


class FrigateTests(HassTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.start_frigate()
        self.reloads = []
        schedule_reload = config_entries.ConfigEntries.async_schedule_reload

        def record_frigate_reload(manager, entry_id):
            # Frigate is not installed here: its reloads are only recorded.
            if manager.async_get_entry(entry_id).domain == "frigate":
                self.reloads.append(entry_id)
            else:
                schedule_reload(manager, entry_id)

        reload = patch.object(config_entries.ConfigEntries, "async_schedule_reload",
                              record_frigate_reload)
        reload.start()
        self.addCleanup(reload.stop)

    async def remove(self, cam):
        self.hass.config_entries.async_remove_subentry(cam.entry, cam.id)
        await self.hass.async_block_till_done()

    def changes(self):
        return [item for item in self.frigate.requests if item[0] != "GET"]

    def refused(self, cam):
        """Placeholders of the camera's repair "Frigate refused it", None without one."""
        issue = ir.async_get(self.hass).async_get_issue("netvue_local", f"frigate_refused_{cam.id}")
        if issue is None:
            return None
        self.assertEqual((issue.translation_key, issue.config_entry_id),
                         ("frigate_refused", cam.entry.entry_id))
        return issue.translation_placeholders

    async def test_new_camera_is_added_like_the_frigate_wizard(self):
        frigate = await self.add_frigate_entry()
        await self.create_entry(name="Entrée")
        sources = [f"{STREAM_URL}#backchannel=0", STREAM_URL, "ffmpeg:entree#audio=opus"]
        self.assertEqual(self.changes(), [
            ("PUT", "config/set", {
                "requires_restart": 1,
                "update_topic": "config/cameras/entree/add",
                "config_data": {"cameras": {"entree": {
                    "enabled": True,
                    "ffmpeg": {
                        "inputs": [
                            {"path": f"{STREAM_URL}_sd", "roles": ["detect"]},
                            {"path": STREAM_URL, "roles": ["record"]},
                        ],
                        "output_args": {"record": "preset-record-generic-audio-copy"},
                    },
                    "detect": {"width": 640, "height": 360, "fps": 5},
                    "objects": {"track": ["person", "car", "dog", "cat"]},
                    "motion": {"mask": {
                        "timestamp": {"friendly_name": "Timestamp", "coordinates":
                                      "0.02,0.02,0.37,0.02,0.37,0.13,0.02,0.13"},
                        "logo": {"friendly_name": "Netvue logo", "coordinates":
                                 "0.8,0.02,0.98,0.02,0.98,0.13,0.8,0.13"},
                    }},
                    "friendly_name": "Entrée",
                }}},
            }, {}),
            ("PUT", "config/set", {
                "requires_restart": 0,
                "config_data": {"go2rtc": {"streams": {"entree": sources}}},
            }, {}),
            ("PUT", "go2rtc/streams/entree", None, {"src": sources[0]}),
        ])
        self.assertEqual(self.reloads, [frigate.entry_id])

        # Offered once: a camera removed from Frigate afterwards does not come back.
        self.frigate.requests.clear()
        entry = self.hass.config_entries.async_entries("netvue_local")[0]
        await self.hass.config_entries.async_reload(entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(self.frigate.requests, [])

    async def test_alerts_follow_the_frigate_name_after_a_rename_in_home_assistant(self):
        await self.add_frigate_entry()
        cam = await self.create_entry(name="Entrée")
        subentry = cam.entry.subentries[cam.id]
        self.assertEqual(subentry.data["frigate_camera"], "entree")
        self.hass.config_entries.async_update_subentry(cam.entry, subentry, title="Porte")
        await self.hass.async_block_till_done()
        self.assertEqual(alert_notification(self.hass, cam.entry, review("entree"))["title"], "Porte")
        self.assertIsNone(alert_notification(self.hass, cam.entry, review("porte")))

    async def test_alerts_follow_a_camera_renamed_in_frigate(self):
        await self.add_frigate_entry()
        cam = await self.create_entry(name="Entrée")
        self.frigate.config = {"cameras": {"porte": {"ffmpeg": {"inputs": [
            {"path": f"{STREAM_URL}_sd", "roles": ["detect"]}]}}}, "go2rtc": {}}
        # Frigate announces itself before its API answers.
        self.frigate.failures = 2
        with patch.object(frigate, "STARTUP_RETRY_DELAY", 0):
            await async_sync_frigate(self.hass, cam.entry)
        self.assertEqual(cam.entry.subentries[cam.id].data["frigate_camera"], "porte")
        self.assertEqual(alert_notification(self.hass, cam.entry, review("porte"))["title"], "Entrée")
        # A camera Frigate no longer reads keeps its name.
        self.frigate.config = {"cameras": {}, "go2rtc": {}}
        await async_sync_frigate(self.hass, cam.entry)
        self.assertEqual(cam.entry.subentries[cam.id].data["frigate_camera"], "porte")
        # A Frigate that never answers keeps the names, and says so.
        self.frigate.failures = frigate.STARTUP_ATTEMPTS
        with (patch.object(frigate, "STARTUP_RETRY_DELAY", 0),
              self.assertLogs("custom_components.netvue_local", "WARNING") as logs):
            await async_sync_frigate(self.hass, cam.entry)
        self.assertIn("not checked", logs.output[0])
        self.assertEqual(self.frigate.failures, 0)

    async def test_frigate_shows_the_name_the_camera_has_in_home_assistant(self):
        await self.add_frigate_entry()
        self.frigate.config = {"cameras": {
            "entree": {"friendly_name": "Entrée", "ffmpeg": {"inputs": [
                {"path": STREAM_URL, "roles": ["record"]}]}},
            # Without a friendly name, Frigate shows "Garage".
            "garage": {"ffmpeg": {"inputs": [
                {"path": "rtsp://127.0.0.1:8554/netvue_192_168_10_3", "roles": ["record"]}]}},
        }, "go2rtc": {}}
        cam = await self.create_entry(name="Entrée")
        await self.create_entry(host="192.168.10.3", name="Garage")
        self.frigate.requests.clear()
        await async_sync_frigate(self.hass, cam.entry)
        self.assertEqual(self.changes(), [])

        def renamed(name):
            return ("PUT", "config/set", {"requires_restart": 0, "config_data": {
                "cameras": {"entree": {"friendly_name": name}}}}, {})

        # Renamed in the camera's settings: the entry reloads, Frigate restarts nothing.
        self.hass.config_entries.async_update_subentry(
            cam.entry, cam.entry.subentries[cam.id], title="Porte")
        await self.hass.async_block_till_done()
        await async_sync_frigate(self.hass, cam.entry)
        self.assertEqual(self.changes(), [renamed("Porte")])
        self.frigate.config["cameras"]["entree"]["friendly_name"] = "Porte"
        # Renamed on its device page: at once.
        self.frigate.requests.clear()
        devices = dr.async_get(self.hass)
        device = devices.async_get_device_by_identifier(("netvue_local", cam.id), cam.entry.entry_id)
        devices.async_update_device(device.id, name_by_user="Portail")
        await self.hass.async_block_till_done(wait_background_tasks=True)
        self.assertEqual(self.changes(), [renamed("Portail")])
        self.assertEqual(
            alert_notification(self.hass, cam.entry, review("entree"))["title"], "Portail")
        # Another change of the device leaves Frigate alone.
        self.frigate.requests.clear()
        devices.async_update_device(device.id, sw_version="2")
        await self.hass.async_block_till_done(wait_background_tasks=True)
        self.assertEqual(self.frigate.requests, [])
        # Found by a go2rtc stream alone: no camera to rename.
        self.frigate.config = {"cameras": {}, "go2rtc": {"streams": {"entree": [STREAM_URL]}}}
        await async_sync_frigate(self.hass, cam.entry)
        self.assertEqual(self.changes(), [])

    async def test_cameras_are_added_one_after_the_other_with_one_frigate_reload(self):
        await self.create_entry(name="Garage")
        await self.create_entry(host="192.168.10.3", name="Jardin")
        frigate = await self.add_frigate_entry()
        await self.hass.config_entries.async_reload(self.bridge_entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual([method for method, *_ in self.frigate.requests],
                         ["GET", "PUT", "PUT", "PUT"] * 2)
        self.assertEqual(self.reloads, [frigate.entry_id])

    async def test_camera_whose_stream_frigate_reads_is_left_alone(self):
        await self.add_frigate_entry()
        reader = {"ffmpeg": {"inputs": [
            {"path": "rtsp://192.168.1.5/live", "roles": ["record"]},
            {"path": f"rtsp://localhost:8554/{STREAM_NAME}_sd", "roles": ["detect"]},
        ]}}
        for config in (
            # Under another name, read directly or through a go2rtc restream.
            {"cameras": {"other": {}, "porch": reader}, "go2rtc": {}},
            {"cameras": {}, "go2rtc": {"streams": {
                "porch": [f"ffmpeg:rtsp://192.168.1.4:8554/{STREAM_NAME}#video=copy"]}}},
        ):
            with self.subTest(config=config):
                self.frigate.requests.clear()
                self.frigate.config = config
                cam = await self.create_entry(name="Garage")
                self.assertEqual(self.changes(), [])
                self.assertEqual(self.reloads, [])
                data = cam.entry.subentries[cam.id].data
                self.assertEqual((data["frigate_offered"], data["frigate_camera"]),
                                 (True, "porch"))
                self.assertEqual(alert_notification(self.hass, cam.entry, review("porch"))["title"],
                                 "Garage")
                self.assertIsNone(alert_notification(self.hass, cam.entry, review("garage")))
                await self.remove(cam)

    async def test_name_taken_in_frigate_is_not_overwritten(self):
        await self.add_frigate_entry()
        other = {"ffmpeg": {"inputs": [{"path": "rtsp://192.168.1.5/live", "roles": ["detect"]}]}}
        for config in ({"cameras": {"garage": other}, "go2rtc": {}},
                       {"cameras": {}, "go2rtc": {"streams": {"garage": ["rtsp://192.168.1.9/x"]}}}):
            with self.subTest(config=config):
                self.frigate.config = config
                with self.assertLogs("custom_components.netvue_local", "WARNING") as logs:
                    cam = await self.create_entry(name="Garage")
                self.assertIn("already named garage", logs.output[0])
                self.assertEqual(self.changes(), [])
                self.assertIs(cam.entry.state, config_entries.ConfigEntryState.LOADED)
                # Not offered: retried at the next load.
                self.assertNotIn("frigate_offered", cam.entry.subentries[cam.id].data)
                self.assertEqual(self.refused(cam), {
                    "camera": "Garage",
                    "error": "a Frigate camera or go2rtc stream is already named garage"})
                # The repair goes with the camera.
                await self.remove(cam)
                self.assertIsNone(self.refused(cam))

    async def test_camera_removed_while_frigate_answers_is_left_removed(self):
        await self.add_frigate_entry()
        self.frigate.config["go2rtc"]["streams"] = {"porch": [STREAM_URL]}
        cam = await self.create_entry()
        camera = cam.entry.subentries[cam.id]
        await self.remove(cam)
        await async_add_to_frigate(self.hass, cam.entry, [ConfigSubentry(
            data=MappingProxyType({"host": camera.data["host"], "stream_name": STREAM_NAME}),
            subentry_type="camera",
            title=camera.title, unique_id=camera.unique_id, subentry_id=cam.id)])
        self.assertEqual(cam.entry.subentries, {})

    async def test_refusing_frigate_does_not_block_the_camera(self):
        await self.add_frigate_entry()
        self.frigate.status = 401
        with self.assertLogs("custom_components.netvue_local", "WARNING") as logs:
            cam = await self.create_entry()
        self.assertIn("HTTP 401", logs.output[0])
        self.assertIs(cam.entry.state, config_entries.ConfigEntryState.LOADED)
        self.assertEqual(self.reloads, [])
        # Frigate's authenticated port: the user changes its integration's URL.
        self.assertEqual(self.refused(cam), {"camera": "Test",
                                             "error": "GET /api/config: HTTP 401"})
        self.assertTrue(all((await _translated(
            self.hass, "issues", "frigate_refused.description")).values()))

        async def reload():
            with self.assertLogs("custom_components.netvue_local", "WARNING"):
                await self.hass.config_entries.async_reload(cam.entry.entry_id)
                await self.hass.async_block_till_done()

        # Frigate starting, or unreachable, tells nothing: the repair stays.
        self.frigate.failures = 1
        await reload()
        self.assertIsNotNone(self.refused(cam))
        await self.frigate.stop()
        await reload()
        self.assertIsNotNone(self.refused(cam))
        await self.frigate.start()
        self.frigate.status = 200
        await self.hass.config_entries.async_reload(cam.entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertTrue(cam.entry.subentries[cam.id].data["frigate_offered"])
        self.assertIsNone(self.refused(cam))

    def ai_config(self, track: list[str], schema: dict, objects: list[str], prompt: str,
                  provider: str = "gemini", roles: tuple[str, ...] = ("descriptions",),
                  described: bool = True, summarized: bool = False, **genai) -> dict:
        """Frigate's configuration with the AI describing objects of the camera "entree"
        (as /api/config shows it, the global settings merged in each camera)."""
        return {
            "cameras": {"entree": {"friendly_name": "Entrée", "ffmpeg": {"inputs": [
                {"path": f"{STREAM_URL}_sd", "roles": ["detect"]}]},
                "objects": {"track": track, "genai": {"enabled": described}},
                "review": {"genai": {"enabled": summarized}}}},
            "go2rtc": {},
            "genai": {"gemini": {"provider": provider, "roles": list(roles), "runtime_options": {
                "thinking_config": {"thinking_level": "low"},
                "response_mime_type": "application/json", "response_json_schema": schema}}},
            "objects": {"genai": {"enabled": described, "objects": objects, "prompt": prompt,
                                  "object_prompts": {}, **genai}},
        }

    async def test_frigate_ai_checks_the_alert_objects_or_all_those_it_tracks(self):
        def schema(labels, descriptions="La phrase demandée, en français.", **gone):
            fields = [*labels, "delivery", "description"]
            return {"type": "object", "properties": {
                **{label: {"type": "boolean", "description": verdict}
                   for label, verdict in labels.items()},
                "delivery": {"type": "boolean",
                             "description": "Livreur ou facteur avec colis ou courrier."},
                "description": {"type": "string", "description": descriptions},
                **gone}, "required": fields, "propertyOrdering": fields}

        def calls(labels, prompt, sent=None, **settings):
            return [
                ("PUT", "config/set", {"requires_restart": 0, "update_topic": "config/genai",
                                       "config_data": {"genai": {"gemini": {"runtime_options": {
                                           "response_mime_type": "application/json",
                                           "response_json_schema": sent or schema(labels),
                                       }}}}}, {}),
                # The cameras get their whole objects settings: Frigate 0.18.4
                # publishes nothing for "object_genai" from its API.
                ("PUT", "config/set", {"requires_restart": 0,
                                       "update_topic": "config/cameras/*/objects",
                                       "config_data": {"objects": {"genai": {
                                           "objects": list(labels), "prompt": prompt,
                                           **settings}}}}, {}),
            ]

        def prompt():
            return self.changes()[1][2]["config_data"]["objects"]["genai"]["prompt"]

        await self.add_frigate_entry()
        cam = await self.create_entry(name="Entrée")
        person = {"person": "Une vraie personne est visible."}
        both = {**person, "car": "Une vraie voiture est visible."}
        # As set up by hand before (docs/frigate.md): people alone, with their prompt.
        by_hand = schema(person, "Ce que fait la personne, en français.")
        by_hand["title"] = "Verdict"
        by_hand["properties"]["description"]["maxLength"] = 120
        self.frigate.config = self.ai_config(["person", "car"], by_hand, ["person"],
                                             "Frigate's default",
                                             object_prompts={"person": "Le prompt v5."})
        self.frigate.requests.clear()
        # No object chosen for the alerts: every object Frigate tracks.
        await async_sync_frigate(self.hass, cam.entry)
        both_prompt = prompt()
        # config/set merges dictionaries: the keys set by hand go, at any depth.
        sent = schema(both)
        sent["title"] = None
        sent["properties"]["description"]["maxLength"] = None
        self.assertEqual(self.changes(), calls(both, both_prompt, sent, object_prompts=None))
        # Frigate's nginx caches its GET answers 5 s: Netvue Local reads what it wrote.
        self.assertEqual(set(self.frigate.cache_bypass), {"1"})
        lines = both_prompt.split("\n")
        # Frigate puts the described object's label in place of {label}.
        self.assertTrue(lines[0].startswith("Un détecteur automatique a signalé : {label}, "))
        self.assertEqual(lines[1:3], [
            "person : true si une vraie personne est visible sur au moins une image, même "
            "floue ou blanchie par l'éclairage infrarouge de nuit ; sinon false, même si une "
            "voiture, un tas de bois, un sac ou un autre objet occupe l'image.",
            "car : true si une vraie voiture est visible sur au moins une image, même floue ou "
            "blanchie par l'éclairage infrarouge de nuit ; sinon false."])
        self.assertTrue(lines[3].startswith("delivery : true seulement si un livreur"))
        self.assertIn("Pour une personne : son geste principal", lines[4])
        self.assertTrue(lines[4].endswith("Si le champ de l'objet signalé ({label}) est false, "
                                          "dis en quelques mots ce qui a trompé le détecteur."))

        # The objects chosen for the alerts: the car's verdict goes.
        self.frigate.config = self.ai_config(["person", "car"], schema(both), ["person", "car"],
                                             both_prompt)
        self.hass.config_entries.async_update_entry(cam.entry, options={"alert_objects": ["person"]})
        await self.hass.async_block_till_done()
        self.frigate.requests.clear()
        await async_sync_frigate(self.hass, cam.entry)
        person_prompt = prompt()
        self.assertEqual(self.changes(), calls(person, person_prompt, schema(person, car=None)))
        self.assertNotIn("car :", person_prompt)

        # Frigate already has them: nothing written.
        self.frigate.config = self.ai_config(["person", "car"], schema(person), ["person"],
                                             person_prompt)
        self.frigate.requests.clear()
        await async_sync_frigate(self.hass, cam.entry)
        self.assertEqual(self.changes(), [])

        # Another label: no advice for people, and its braces kept from Frigate's formatting.
        self.hass.config_entries.async_update_entry(cam.entry, options={"alert_objects": ["a{b}"]})
        await self.hass.async_block_till_done()
        self.frigate.requests.clear()
        await async_sync_frigate(self.hass, cam.entry)
        other_prompt = prompt()
        self.assertNotIn("Pour une personne", other_prompt)
        self.assertIn("a{{b}} : true si un vrai objet « a{{b}} » est visible", other_prompt)
        self.assertEqual(other_prompt.format(label="a{b}").split("\n")[1][:8], "a{b} : t")

    async def test_frigate_ai_is_left_alone_without_a_gemini_describing_objects(self):
        await self.add_frigate_entry()
        cam = await self.create_entry(name="Entrée")
        for config in (self.ai_config(["person"], {}, [], "", roles=("embeddings",)),
                       self.ai_config(["person"], {}, [], "", provider="openai"),
                       # Objects not described: nothing to check.
                       self.ai_config(["person"], {}, [], "", described=False),
                       # Frigate 0.17: one provider, its settings at the top.
                       {**self.ai_config(["person"], {}, [], ""), "genai": {
                           "provider": "gemini", "api_key": None, "roles": None}},
                       {"cameras": {}, "go2rtc": {}}):
            self.frigate.config = config
            self.frigate.requests.clear()
            await async_sync_frigate(self.hass, cam.entry)
            self.assertEqual(self.changes(), [])
        # Its JSON answer would break Frigate's chat and review summaries: said.
        for config in (self.ai_config(["person"], {}, [], "", roles=("descriptions", "chat")),
                       self.ai_config(["person"], {}, [], "", summarized=True)):
            self.frigate.config = config
            self.frigate.requests.clear()
            with self.assertLogs(frigate.__name__, "WARNING") as logs:
                await async_sync_frigate(self.hass, cam.entry)
            self.assertIn("chat or review summaries", logs.output[-1])
            self.assertEqual(self.changes(), [])
        # Refused by Frigate: said, nothing else written.
        self.frigate.config = self.ai_config(["person"], {}, [], "")
        self.frigate.refusals = 1
        self.frigate.requests.clear()
        with self.assertLogs(frigate.__name__, "WARNING") as logs:
            await async_sync_frigate(self.hass, cam.entry)
        self.assertIn("AI", logs.output[-1])
        self.assertEqual([path for _, path, body, _ in self.changes()], ["config/set"])

    async def test_without_enabled_frigate_nothing_is_requested(self):
        frigate = await self.add_frigate_entry()
        await self.hass.config_entries.async_set_disabled_by(
            frigate.entry_id, config_entries.ConfigEntryDisabler.USER)
        cam = await self.create_entry()
        self.assertEqual(self.frigate.requests, [])
        self.assertIs(cam.entry.state, config_entries.ConfigEntryState.LOADED)

    async def test_a_sub_label_frigate_does_not_take_is_only_logged(self):
        await async_set_sub_label(self.hass, "a", "fausse alerte")  # Frigate not installed
        await self.add_frigate_entry()
        self.frigate.status = 404  # an object Frigate no longer has
        with self.assertLogs(frigate.__name__, "WARNING") as logs:
            await async_set_sub_label(self.hass, "a", "fausse alerte")
            await self.frigate.stop()
            await async_set_sub_label(self.hass, "b", "")
        self.assertEqual(len(logs.records), 2)
        self.assertEqual([request[:3] for request in self.frigate.requests],
                         [("POST", "events/a/sub_label", {"subLabel": "fausse alerte"})])

    async def test_an_object_id_stays_one_segment_of_the_sub_label_path(self):
        # It comes from MQTT: it must not reach another admin route of Frigate.
        await self.add_frigate_entry()
        await async_set_sub_label(self.hass, "../restart?", "fausse alerte")
        (method, path, body, query), = self.frigate.requests
        self.assertEqual((method, path, body, query),
                         ("POST", "events/../restart?/sub_label", {"subLabel": "fausse alerte"}, {}))

    async def test_a_camera_moved_to_a_new_address_keeps_its_frigate_stream(self):
        await self.add_frigate_entry()
        cam = await self.create_entry(name="Entrée")
        self.frigate.requests.clear()
        subentry = cam.entry.subentries[cam.id]
        self.hass.config_entries.async_update_subentry(
            cam.entry, subentry, unique_id="192.168.10.9",
            data={**subentry.data, "host": "192.168.10.9"})
        await self.hass.async_block_till_done()
        # Frigate reads the same bridge stream, now from the new address.
        self.assertEqual(self.frigate.requests, [])
        self.assertEqual(self.bridge.cameras["192.168.10.9"]["rtsp_url"], STREAM_URL)
        self.assertEqual(alert_notification(self.hass, cam.entry, review("entree"))["title"], "Entrée")

    async def test_camera_offered_before_names_were_stored_gets_its_name_from_frigate(self):
        await self.add_frigate_entry()
        self.frigate.config = {"cameras": {"entree": {"ffmpeg": {"inputs": [
            {"path": STREAM_URL, "roles": ["detect"]}]}}}, "go2rtc": {}}
        cam = await self.create_entry(name="Entrée")
        subentry = cam.entry.subentries[cam.id]
        self.hass.config_entries.async_update_subentry(cam.entry, subentry, data={
            "host": subentry.data["host"], "stream_name": STREAM_NAME, "frigate_offered": True})
        self.frigate.requests.clear()
        await self.hass.config_entries.async_reload(cam.entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(self.frigate.requests, [])  # offered: not added again
        await async_sync_frigate(self.hass, cam.entry)
        self.assertEqual(cam.entry.subentries[cam.id].data["frigate_camera"], "entree")
        # Frigate showed "Entree"; it now shows the name in Home Assistant.
        self.assertEqual(self.changes(), [("PUT", "config/set", {"requires_restart": 0, "config_data": {
            "cameras": {"entree": {"friendly_name": "Entrée"}}}}, {})])
