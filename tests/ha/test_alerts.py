"""Frigate alerts of the Netvue cameras sent to the phones chosen on the bridge."""

import asyncio
from datetime import datetime, time, timedelta
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.components.lovelace.const import LOVELACE_DATA
from homeassistant.core import ServiceCall

from custom_components.netvue_local import alerts
from custom_components.netvue_local.alerts import (
    alert_notification, in_alert_hours, read_description)
from harness import HassTestCase


def review(camera="garage", severity="alert", kind="new", before=None, review_id="1733-abc",
           **data):
    return json.dumps({"type": kind, "before": {"severity": before or severity}, "after": {
        "id": review_id, "camera": camera, "severity": severity,
        "data": {"objects": ["person"], "detections": ["1733.5-xyz"], **data},
    }})


def describe(object_id: str, description: str, person: bool = True, delivery: bool = False,
             camera: str = "garage", **verdicts: bool) -> str:
    """A Frigate description message carrying Gemini's JSON answer (docs/frigate.md)."""
    answer = json.dumps({"person": person, "delivery": delivery, **verdicts,
                         "description": description})
    return json.dumps({"type": "description", "id": object_id, "description": answer,
                       "camera": camera})


class AlertsTests(HassTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.sent: list[tuple[str, dict]] = []
        self.listeners: list[tuple[str, object]] = []
        self.tracked: set[str] = set()

        async def subscribe(_hass, topic, listener):
            self.listeners.append((topic, listener))

            # Adding a camera reloads the entry, which subscribes again.
            return lambda: self.listeners.remove((topic, listener))

        for item in (
            patch.object(alerts.mqtt, "async_wait_for_mqtt_client",
                         AsyncMock(return_value=True)),
            patch.object(alerts.mqtt, "async_subscribe", subscribe),
        ):
            item.start()
            self.addCleanup(item.stop)

    def add_phone(self, device_name: str, title: str | None = None) -> str:
        """A Companion app entry and its notify service, as mobile_app creates them."""
        entry = config_entries.ConfigEntry(
            data={"device_name": device_name}, domain="mobile_app", title=title or device_name,
            version=1, minor_version=1, source="user", options={}, unique_id=device_name,
            discovery_keys={}, subentries_data=(),
        )
        self.hass.config_entries._entries[entry.entry_id] = entry
        service = f"mobile_app_{device_name.lower().replace(' ', '_')}"

        async def notify(call: ServiceCall) -> None:
            self.sent.append((service, dict(call.data)))
        self.hass.services.async_register("notify", service, notify)
        return service

    async def choose_phones(self, phones: list[str], **options) -> dict:
        flow = self.hass.config_entries.options
        result = await flow.async_init(self.bridge_entry.entry_id)
        self.assertEqual(result["step_id"], "init")
        selector = next(iter(result["data_schema"].schema.values())).config
        result = await flow.async_configure(
            result["flow_id"], {"alert_phones": phones, **options})
        self.assertEqual(result["type"], "create_entry")
        return selector

    async def receive(self, payload: str, topic: str = "frigate/reviews") -> None:
        if topic == "frigate/tracked_object_update" and payload.startswith("{"):
            # Frigate publishes an object before describing it: a person, unless
            # tracked here (or added to self.tracked to leave its label unknown).
            update = json.loads(payload)
            if (object_id := update.get("id")) is not None and object_id not in self.tracked:
                await self.track(object_id, camera=update.get("camera", "garage"))
        for subscribed, listener in self.listeners:
            if subscribed == topic:
                listener(SimpleNamespace(payload=payload))
        await self.hass.async_block_till_done()

    async def track(self, object_id: str, label: str = "person", camera: str = "garage") -> None:
        """Frigate's message about a new tracked object."""
        self.tracked.add(object_id)
        state = {"id": object_id, "camera": camera, "label": label}
        await self.receive(json.dumps({"type": "new", "before": state, "after": state}),
                           "frigate/events")

    async def test_an_alert_of_a_netvue_camera_reaches_every_chosen_phone(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        other = self.add_phone("Pixel")
        self.add_phone("Tablet")
        await self.choose_phones([mine, other])

        await self.receive(review(objects=["person", "person-verified", "car"]))

        expected = {
            "title": "Garage", "message": "person, car",
            "data": {"group": "frigate-garage", "tag": "1733-abc",
                     "image": "/api/frigate/notifications/1733.5-xyz/snapshot.jpg",
                     # Touching it opens the alert's clip.
                     "url": "/api/frigate/notifications/1733.5-xyz/garage/clip.mp4",
                     "clickAction": "/api/frigate/notifications/1733.5-xyz/garage/clip.mp4"},
        }
        self.assertEqual(sorted(self.sent, key=lambda sent: sent[0]),
                         [(mine, expected), (other, expected)])

    async def test_touching_an_alert_opens_the_chosen_page_for_its_camera(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        card = ("?advanced-camera-card-action.camera_select=camera.garage"
                "&advanced-camera-card-action.review")
        clip = "/api/frigate/notifications/1733.5-xyz/garage/clip.mp4"
        for page, url in (
            ("clip", clip),
            # A dashboard opens on the alert's camera in an Advanced Camera Card.
            ("/dashboard-camera/0", "/dashboard-camera/0" + card),
            ("/lovelace/cameras?camera={camera}", "/lovelace/cameras?camera=garage"),
        ):
            with self.subTest(page=page):
                self.sent.clear()
                await self.choose_phones([mine], alert_url=page)
                await self.receive(review(review_id=page))
                (_, sent), = self.sent
                self.assertEqual((sent["data"]["url"], sent["data"]["clickAction"]), (url, url))

    async def test_the_dashboards_are_offered_as_pages_to_open(self):
        await self.setup_bridge()
        self.hass.data[LOVELACE_DATA] = SimpleNamespace(dashboards={
            None: SimpleNamespace(url_path=None, config=None),
            "dashboard-camera": SimpleNamespace(url_path="dashboard-camera",
                                                config={"title": "Camera"}),
        })
        result = await self.hass.config_entries.options.async_init(self.bridge_entry.entry_id)
        selector = next(value for key, value in result["data_schema"].schema.items()
                        if key == "alert_url").config
        self.assertEqual(selector["options"], [
            {"value": "clip", "label": "clip"},
            {"value": "/dashboard-camera/0", "label": "Camera"},
            {"value": "/lovelace/0", "label": "Overview"},
        ])
        self.assertTrue(selector["custom_value"])
        # The help text shows "{camera}" literally, not as a missing value.
        self.assertEqual(result["description_placeholders"], {"camera": "{camera}"})

    async def test_frigate_starting_checks_the_camera_names_again(self):
        cam = await self.create_entry(name="Garage")
        with patch.object(alerts, "async_sync_frigate", AsyncMock()) as follow:
            await self.receive("offline", "frigate/available")
            follow.assert_not_called()
            await self.receive("online", "frigate/available")
            await self.hass.async_block_till_done(wait_background_tasks=True)
        follow.assert_awaited_once_with(self.hass, cam.entry)

    async def test_no_phone_chosen_sends_nothing(self):
        await self.create_entry(name="Garage")
        self.add_phone("iPhone mtx")
        await self.receive(review())
        self.assertEqual(self.sent, [])

    async def test_a_removed_phone_does_not_stop_the_others(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        gone = self.add_phone("Old phone")
        await self.choose_phones([gone, mine])
        self.hass.services.async_remove("notify", gone)

        with self.assertLogs(alerts.__name__, "WARNING"):
            await self.receive(review())
        self.assertEqual([phone for phone, _ in self.sent], [mine])

    async def test_the_options_list_the_phones_and_keep_a_removed_choice(self):
        await self.setup_bridge()
        mine = self.add_phone("iPhone mtx", title="iPhone de Matis")
        gone = self.add_phone("Old phone")
        await self.choose_phones([gone])
        self.hass.services.async_remove("notify", gone)

        selector = await self.choose_phones([mine])

        self.assertEqual(selector["options"], [
            {"value": gone, "label": gone},
            {"value": mine, "label": "iPhone de Matis"},
        ])
        self.assertTrue(selector["multiple"])
        self.assertEqual(self.bridge_entry.options, {"alert_phones": [mine]})

    async def test_a_review_is_notified_once_and_the_delay_runs_from_the_last_detection_of_an_object(self):
        await self.create_entry(name="Garage")
        await self.create_entry(name="Jardin", host="192.168.129.1")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine], alert_delay=5)
        start = datetime(2026, 12, 9, 10, 0, tzinfo=alerts.dt_util.UTC)

        with patch.object(alerts.dt_util, "utcnow", return_value=start):
            await self.receive(review(review_id="1"))
            await self.receive(review(review_id="1", kind="update"))
            await self.receive(review(review_id="2"))
            await self.receive(review(camera="jardin", review_id="other camera"))
            await self.receive(review(camera="jardin", review_id="car", objects=["car"]))
        # A person still seen, though not notified, holds the next alerts back.
        with patch.object(alerts.dt_util, "utcnow", return_value=start + timedelta(minutes=3)):
            await self.receive(review(review_id="held"))
        with patch.object(alerts.dt_util, "utcnow", return_value=start + timedelta(minutes=7)):
            await self.receive(review(review_id="still held"))
        with patch.object(alerts.dt_util, "utcnow", return_value=start + timedelta(minutes=12)):
            await self.receive(review(review_id="3"))

        self.assertEqual([sent["data"]["tag"] for _, sent in self.sent], ["1", "car", "3"])

    async def test_an_ai_description_quietly_replaces_the_text_of_its_alert(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine])
        await self.receive(review(detections=["a"]))
        # An object joining the review after its notification is described too.
        await self.receive(review(kind="update", detections=["a", "b"]))
        for payload in (
            describe("b", "Un livreur dépose un colis."),
            describe("unknown", "Not one of our alerts."),
            describe("a", "   "),
            json.dumps({"type": "face", "id": "a", "description": "x"}),
            json.dumps(["a"]),
            "not json",
        ):
            await self.receive(payload, "frigate/tracked_object_update")

        alert, described = (sent for _, sent in self.sent)
        self.assertEqual(described, {**alert, "message": "Un livreur dépose un colis.", "data": {
            **alert["data"], "alert_once": True, "push": {"interruption-level": "passive"}}})

    async def test_a_delivery_rings_even_when_its_alert_was_held_back(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine], alert_start="22:00:00", alert_end="07:00:00")
        noon = datetime(2026, 12, 9, 12, tzinfo=alerts.dt_util.get_default_time_zone())
        with patch.object(alerts.dt_util, "now", return_value=noon):
            await self.receive(review(detections=["a"]))
        for payload in (describe("a", "Un livreur dépose un colis.", delivery=True),
                        describe("a", "Le livreur repart.", delivery=True),
                        describe("b", "Une personne passe.")):
            await self.receive(payload, "frigate/tracked_object_update")

        delivery, again = (sent for _, sent in self.sent)
        self.assertEqual(delivery, {"title": "Garage",
                                    "message": "Delivery: Un livreur dépose un colis.",
                                    "data": {"group": "frigate-garage", "tag": "a",
                                             "image": "/api/frigate/notifications/a/snapshot.jpg",
                                             "url": "/api/frigate/notifications/a/garage/clip.mp4",
                                             "clickAction":
                                                 "/api/frigate/notifications/a/garage/clip.mp4"}})
        # It rings once: a new description of it only updates the text.
        self.assertEqual(again["data"]["push"], {"interruption-level": "passive"})

    async def test_a_delivery_rings_despite_the_delay_but_not_from_a_camera_not_chosen(self):
        await self.create_entry(name="Garage")
        jardin = await self.create_entry(name="Jardin", host="192.168.129.1")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine], alert_delay=10, alert_cameras=[jardin.id])
        await self.receive(review(camera="jardin", review_id="first", detections=["a"]))
        await self.receive(review(camera="jardin", review_id="held", detections=["b"]))
        await self.receive(describe("c", "Un colis au garage.", delivery=True),
                           "frigate/tracked_object_update")
        await self.receive(describe("b", "Un colis au jardin.", delivery=True, camera="jardin"),
                           "frigate/tracked_object_update")
        self.assertEqual([(sent["data"]["tag"], sent["message"]) for _, sent in self.sent],
                         [("first", "person"), ("held", "Delivery: Un colis au jardin.")])

    async def test_a_delivery_rings_again_on_its_sent_alert(self):
        self.hass.config.language = "fr"
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine])
        logged = []
        self.hass.bus.async_listen("logbook_entry", lambda event: logged.append(event.data))
        await self.receive(review(detections=["a"]))
        await self.receive(describe("a", "Un colis devant la porte.", delivery=True),
                           "frigate/tracked_object_update")
        alert, delivery = (sent for _, sent in self.sent)
        # Labelled: it may ring outside the hours, and the phrase need not say why.
        self.assertEqual(delivery, {**alert, "message": "Livraison : Un colis devant la porte."})
        self.assertEqual([entry["message"] for entry in logged],
                         ["Livraison : Un colis devant la porte."])

    async def test_an_alert_whose_person_the_ai_does_not_see_is_withdrawn(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine])
        logged = []
        self.hass.bus.async_listen("logbook_entry", lambda event: logged.append(event.data))
        await self.receive(review(review_id="nobody", detections=["a"]))
        await self.receive(review(review_id="with a car", detections=["b"],
                                  objects=["person", "car"]))
        await self.receive(review(review_id="described", detections=["c", "d"]))
        await self.receive(review(review_id="two people", detections=["e", "f"]))
        await self.receive(review(review_id="car joined", detections=["g"]))
        await self.receive(review(review_id="car joined", kind="update", detections=["g", "h"],
                                  objects=["person", "car"]))
        for payload in (describe("a", "Du brouillard.", person=False),
                        describe("b", "Du brouillard.", person=False),
                        describe("c", "Une personne ouvre le portail."),
                        describe("d", "Du brouillard.", person=False),
                        describe("e", "Du brouillard.", person=False),
                        describe("g", "Du brouillard.", person=False),
                        describe("f", "Une personne passe.")):
            await self.receive(payload, "frigate/tracked_object_update")

        withdrawn = [sent for _, sent in self.sent if sent["message"] == "clear_notification"]
        self.assertEqual(withdrawn, [{"message": "clear_notification", "data": {"tag": "nobody"}}])
        self.assertEqual([entry["message"] for entry in logged],
                         ["Une personne ouvre le portail.", "Une personne passe."])

        await self.receive(review(review_id="two people again", detections=["i", "j"]))
        for object_id in ("i", "j"):
            await self.receive(describe(object_id, "Du brouillard.", person=False),
                               "frigate/tracked_object_update")
        withdrawn = [sent for _, sent in self.sent if sent["message"] == "clear_notification"]
        self.assertEqual(withdrawn[-1]["data"], {"tag": "two people again"})
        self.assertEqual(len(withdrawn), 2)

    async def test_a_person_alert_is_decided_by_its_people_alone(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine], alert_objects=["person"])
        for review_id, person, car in (("described car", "a", "b"), ("parked car", "c", "d")):
            await self.receive(review(review_id=review_id, detections=[person, car],
                                      objects=["person", "car"]))
            await self.track(car, label="car")
        for payload in (
            # The car's description leaves the alert alone, before and after the
            # verdict on its person.
            describe("b", "Une voiture garée.", person=False),
            describe("a", "Du brouillard.", person=False),
            describe("b", "La voiture part.", person=False),
            # A car never described does not keep the alert either.
            describe("c", "Du brouillard.", person=False),
        ):
            await self.receive(payload, "frigate/tracked_object_update")
        self.assertEqual([(sent["data"]["tag"], sent["message"]) for _, sent in self.sent], [
            ("described car", "person, car"), ("parked car", "person, car"),
            ("described car", "clear_notification"), ("parked car", "clear_notification")])

    async def test_another_object_described_does_not_end_the_wait_for_the_ai(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine], alert_objects=["person"], alert_ai_wait=30)
        with patch.object(alerts, "async_call_later", return_value=Mock()):
            await self.receive(review(detections=["a", "b"], objects=["person", "car"]))
            await self.track("b", label="car")
            await self.receive(describe("b", "Une voiture garée.", person=False),
                               "frigate/tracked_object_update")
            self.assertEqual(self.sent, [])
            await self.receive(describe("a", "Une personne ouvre le portail."),
                               "frigate/tracked_object_update")
        self.assertEqual([sent["message"] for _, sent in self.sent],
                         ["Une personne ouvre le portail."])

    async def test_the_description_of_an_object_other_than_a_person_replaces_its_alert_text(self):
        # The JSON schema holds for every object described: a car's answer says
        # whether a person is there, which tells nothing about the car.
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine])
        await self.receive(review(review_id="car", detections=["c"], objects=["car"]))
        await self.track("c", label="car")
        await self.receive(describe("c", "Une voiture se gare.", person=False),
                           "frigate/tracked_object_update")
        alert, described = (sent for _, sent in self.sent)
        self.assertEqual(described["message"], "Une voiture se gare.")

    async def test_an_answer_without_a_phrase_still_withdraws_its_alert(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine])
        await self.receive(review(review_id="fog", detections=["a"]))
        await self.receive(describe("a", "", person=False), "frigate/tracked_object_update")
        self.assertEqual(self.sent[-1][1], {"message": "clear_notification",
                                            "data": {"tag": "fog"}})

    async def test_a_person_alert_waits_for_the_ai_and_rings_with_its_description(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine], alert_ai_wait=30)
        timers = {}

        def call_later(_hass, delay, action):
            self.assertEqual(delay, 30)
            cancel = Mock()
            timers[len(timers)] = (action, cancel)
            return cancel

        with patch.object(alerts, "async_call_later", call_later):
            await self.receive(review(review_id="seen", detections=["a"]))
            await self.receive(review(review_id="nobody", detections=["b"]))
            await self.receive(review(review_id="silent", detections=["c"]))
            await self.receive(review(review_id="car joined", detections=["d"]))
            await self.receive(review(review_id="car", detections=["e"], objects=["car"]))
            self.assertEqual([sent["data"]["tag"] for _, sent in self.sent], ["car"])

            await self.receive(review(review_id="car joined", kind="update",
                                      detections=["d", "e2"], objects=["person", "car"]))
            for payload in (describe("a", "Une personne ouvre le portail."),
                            describe("b", "Du brouillard.", person=False)):
                await self.receive(payload, "frigate/tracked_object_update")
            timers[2][0](None)  # the AI did not describe "silent" in time
            await self.hass.async_block_till_done()

        sent = {notification["data"]["tag"]: notification for _, notification in self.sent}
        self.assertEqual(list(sent), ["car", "car joined", "seen", "silent"])
        self.assertEqual(sent["seen"]["message"], "Une personne ouvre le portail.")
        self.assertNotIn("push", sent["seen"]["data"])
        self.assertEqual(sent["silent"]["message"], "person")
        # Answered before the wait: the timers of the other alerts are cancelled.
        for index in (0, 1, 3):
            timers[index][1].assert_called_once_with()

    async def test_reloading_while_an_alert_waits_for_the_ai(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine], alert_ai_wait=30)
        call_later, cancels = alerts.async_call_later, []

        def waiting(hass, delay, action):
            cancels.append(Mock(wraps=call_later(hass, delay, action)))
            return cancels[-1]

        with patch.object(alerts, "async_call_later", waiting):
            await self.receive(review())
        self.assertTrue(await self.hass.config_entries.async_reload(self.bridge_entry.entry_id))
        await self.hass.async_block_till_done()
        self.assertIs(self.bridge_entry.state, ConfigEntryState.LOADED)
        cancels[0].assert_called_once_with()
        self.assertEqual(self.sent, [])

    async def test_objects_not_chosen_do_not_stop_the_wait_for_the_ai(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine], alert_objects=["person"], alert_ai_wait=30)
        with patch.object(alerts, "async_call_later", return_value=Mock()):
            await self.receive(review(review_id="parked car", detections=["a", "b"],
                                      objects=["person", "car"]))
            await self.receive(describe("a", "Une voiture garée.", person=False),
                               "frigate/tracked_object_update")
            await self.receive(describe("b", "Une voiture garée.", person=False),
                               "frigate/tracked_object_update")
        self.assertEqual(self.sent, [])

    async def test_an_alert_the_ai_found_false_does_not_hold_the_next_ones_back(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine], alert_delay=10, alert_ai_wait=30)
        with patch.object(alerts, "async_call_later", return_value=Mock()):
            await self.receive(review(review_id="fog", detections=["a"]))
            await self.receive(describe("a", "Du brouillard.", person=False),
                               "frigate/tracked_object_update")
            await self.receive(review(review_id="fog", kind="update", detections=["a"]))
            await self.receive(review(review_id="someone", detections=["b"]))
            await self.receive(describe("b", "Un homme traverse la cour."),
                               "frigate/tracked_object_update")
            # A person the AI then sees in the false alert brings it back.
            await self.receive(review(review_id="fog", kind="update", detections=["a", "c"]))
            await self.receive(describe("c", "Un livreur dépose un carton."),
                               "frigate/tracked_object_update")
            # So does another object joining it, after the delay.
            later = alerts.dt_util.utcnow() + timedelta(minutes=11)
            with patch.object(alerts.dt_util, "utcnow", return_value=later):
                await self.receive(review(review_id="smoke", detections=["d"]))
                await self.receive(describe("d", "De la fumée.", person=False),
                                   "frigate/tracked_object_update")
                await self.receive(review(review_id="smoke", kind="update",
                                          detections=["d", "e"], objects=["person", "car"]))

        self.assertEqual([(sent["data"]["tag"], sent["message"]) for _, sent in self.sent],
                         [("someone", "Un homme traverse la cour."),
                          ("fog", "Un livreur dépose un carton."),
                          ("smoke", "person")])

    async def test_a_description_in_plain_text_is_shown_without_flags(self):
        # From a provider or a prompt without the JSON answer.
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine])
        await self.receive(review(detections=["a"]))
        for object_id, text in (("a", "Aucune personne"), ("b", "Livraison : un colis.")):
            await self.receive(json.dumps({"type": "description", "id": object_id,
                                           "description": text, "camera": "garage"}),
                               "frigate/tracked_object_update")

        alert, described = (sent for _, sent in self.sent)
        self.assertEqual(described, {**alert, "message": "Aucune personne", "data": {
            **alert["data"], "alert_once": True, "push": {"interruption-level": "passive"}}})

    async def test_an_object_the_ai_then_sees_a_person_in_no_longer_counts_as_nobody(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine])
        await self.receive(review(review_id="r", detections=["a"]))
        # Its second description (end of tracking) sees the person the first missed.
        await self.receive(describe("a", "Du brouillard.", person=False),
                           "frigate/tracked_object_update")
        await self.receive(describe("a", "Une personne ouvre le portail."),
                           "frigate/tracked_object_update")
        await self.receive(review(review_id="r", kind="update", detections=["a", "b"]))
        await self.receive(describe("b", "Du brouillard.", person=False),
                           "frigate/tracked_object_update")

        withdrawn = [sent for _, sent in self.sent if sent["message"] == "clear_notification"]
        self.assertEqual(len(withdrawn), 1)
        self.assertEqual(self.sent[-1][1]["message"], "Une personne ouvre le portail.")

    async def test_a_person_the_ai_saw_is_not_withdrawn_by_its_next_description(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine])
        await self.receive(review(review_id="r", detections=["a"]))
        # The description at the end of tracking may miss the person the first saw.
        await self.receive(describe("a", "Une personne ouvre le portail."),
                           "frigate/tracked_object_update")
        await self.receive(describe("a", "Du brouillard.", person=False),
                           "frigate/tracked_object_update")
        self.assertNotIn("clear_notification", [sent["message"] for _, sent in self.sent])

    async def test_frigate_labels_the_objects_the_ai_sees_no_person_in(self):
        # Without a phone too: a dashboard hides their clips.
        self.hass.config.language = "fr"
        await self.create_entry(name="Garage")
        await self.start_frigate()
        await self.add_frigate_entry()
        for payload in (
            describe("a", "Du brouillard.", person=False),
            # Its next description sees the person: the label goes, for good.
            describe("a", "Une personne ouvre le portail."),
            describe("a", "Du brouillard.", person=False),
            describe("b", "Une personne passe."),
            describe("b", "Du brouillard.", person=False),
            describe("c", "", person=False),
            describe("c", "Du brouillard.", person=False),
            describe("d", "Un colis devant la porte.", person=False, delivery=True),
            describe("e", "Du brouillard.", person=False, camera="voisin"),
            json.dumps({"type": "description", "id": "f", "description": "Aucune personne",
                        "camera": "garage"}),
        ):
            await self.receive(payload, "frigate/tracked_object_update")
            await self.hass.async_block_till_done(wait_background_tasks=True)

        self.assertEqual([request[:3] for request in self.frigate.requests], [
            ("POST", "events/a/sub_label", {"subLabel": "fausse alerte"}),
            ("POST", "events/a/sub_label", {"subLabel": ""}),
            ("POST", "events/c/sub_label", {"subLabel": "fausse alerte"}),
        ])

    async def test_frigate_labels_an_object_by_the_verdict_named_after_its_label(self):
        await self.create_entry(name="Garage")
        await self.start_frigate()
        await self.add_frigate_entry()
        logged = []
        self.hass.bus.async_listen("logbook_entry",
                                   lambda event: logged.append(event.data["message"]))
        for payload in ("not json", json.dumps(["a"]), json.dumps({"type": "new"}),
                        json.dumps({"type": "new", "after": None})):
            await self.receive(payload, "frigate/events")
        await self.track("parked", label="car")
        await self.track("reflection", label="car")
        # Tracked before Home Assistant started, and described before Frigate's
        # next message about it: its label is unknown.
        self.tracked.add("restarted")
        for payload in (
            describe("parked", "Une voiture garée.", person=False),
            describe("reflection", "Un reflet sur la vitre.", person=False, car=False),
            describe("restarted", "Du brouillard.", person=False),
        ):
            await self.receive(payload, "frigate/tracked_object_update")
            await self.hass.async_block_till_done(wait_background_tasks=True)

        self.assertEqual([request[:3] for request in self.frigate.requests], [
            ("POST", "events/reflection/sub_label", {"subLabel": "false alarm"}),
        ])
        self.assertEqual(logged, ["Une voiture garée.", "Du brouillard."])

    async def test_frigate_gets_the_labels_of_an_object_in_the_order_of_its_descriptions(self):
        await self.create_entry(name="Garage")
        await self.start_frigate()
        await self.add_frigate_entry()
        self.frigate.hold = asyncio.Event()  # Frigate slow to answer
        # Frigate describes an object twice; both answers may come at once.
        await self.receive(describe("a", "Du brouillard.", person=False),
                           "frigate/tracked_object_update")
        await self.receive(describe("a", "Une personne passe."), "frigate/tracked_object_update")
        await asyncio.sleep(0.2)
        self.assertEqual(len(self.frigate.requests), 1)
        self.frigate.hold.set()
        await self.hass.async_block_till_done(wait_background_tasks=True)
        self.assertEqual([request[2] for request in self.frigate.requests],
                         [{"subLabel": "false alarm"}, {"subLabel": ""}])

    async def test_a_camera_down_for_five_minutes_is_notified_then_its_return(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        # At any hour: the alert hours do not apply.
        await self.choose_phones([mine], alert_start="22:00:00", alert_end="07:00:00")
        coordinator = self.bridge_entry.runtime_data
        start = datetime(2026, 12, 9, 10, 0, tzinfo=alerts.dt_util.UTC)
        self.rtsp_available = False
        with patch.object(alerts.dt_util, "now", return_value=start):
            for minutes in (0, 4, 5, 6):
                with patch.object(alerts.dt_util, "utcnow",
                                  return_value=start + timedelta(minutes=minutes)):
                    await coordinator.async_refresh()
            self.rtsp_available = True
            await coordinator.async_refresh()
            await coordinator.async_refresh()
        await self.hass.async_block_till_done()

        offline, back = (sent for _, sent in self.sent)
        tag = offline["data"]["tag"]
        self.assertEqual(offline, {"title": "Garage", "message": "Camera offline",
                                   "data": {"tag": tag}})
        self.assertEqual(back, {"title": "Garage", "message": "Camera back online", "data": {
            "tag": tag, "push": {"interruption-level": "passive"}}})

    async def test_reloading_neither_notifies_an_outage_again_nor_forgets_its_end(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine])
        start = datetime(2026, 12, 9, 10, 0, tzinfo=alerts.dt_util.UTC)
        self.rtsp_available = False
        for minutes in (0, 5, "reload", 6, 11, 20, "reload", 21):
            if minutes == "reload":
                self.assertTrue(await self.hass.config_entries.async_reload(
                    self.bridge_entry.entry_id))
                continue
            self.rtsp_available = minutes == 21  # back
            with patch.object(alerts.dt_util, "utcnow",
                              return_value=start + timedelta(minutes=minutes)):
                await self.bridge_entry.runtime_data.async_refresh()
        await self.hass.async_block_till_done()
        self.assertEqual([sent["message"] for _, sent in self.sent],
                         ["Camera offline", "Camera back online"])

    async def test_an_offline_camera_not_chosen_for_alerts_is_not_notified(self):
        await self.create_entry(name="Garage")
        await self.create_entry(name="Jardin", host="192.168.129.1")
        mine = self.add_phone("iPhone mtx")
        jardin = next(camera_id for camera_id, camera in self.bridge_entry.subentries.items()
                      if camera.title == "Jardin")
        await self.choose_phones([mine], alert_cameras=[jardin])
        coordinator = self.bridge_entry.runtime_data
        start = datetime(2026, 12, 9, 10, 0, tzinfo=alerts.dt_util.UTC)
        self.rtsp_available = False
        for minutes in (0, 5):
            with patch.object(alerts.dt_util, "utcnow",
                              return_value=start + timedelta(minutes=minutes)):
                await coordinator.async_refresh()
        await self.hass.async_block_till_done()
        self.assertEqual([sent["title"] for _, sent in self.sent], ["Jardin"])

    async def test_a_poll_before_the_reload_of_a_removed_camera_does_not_fail(self):
        await self.create_entry(name="Garage")
        jardin = await self.create_entry(name="Jardin", host="192.168.129.1")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine])
        coordinator = self.bridge_entry.runtime_data
        start = datetime(2026, 12, 9, 10, 0, tzinfo=alerts.dt_util.UTC)
        self.rtsp_available = False
        with patch.object(alerts.dt_util, "utcnow", return_value=start):
            await coordinator.async_refresh()
        # Removed, and the poll comes before the reload.
        with patch.object(self.hass.config_entries, "async_schedule_reload"):
            self.hass.config_entries.async_remove_subentry(jardin.entry, jardin.id)
        with patch.object(alerts.dt_util, "utcnow", return_value=start + timedelta(minutes=5)):
            await coordinator.async_refresh()
        await self.hass.async_block_till_done()
        self.assertEqual(sorted(sent["title"] for _, sent in self.sent), ["Garage", "Jardin"])

    async def test_ai_descriptions_of_netvue_cameras_go_to_the_logbook(self):
        await self.create_entry(name="Garage")
        logged = []
        self.hass.bus.async_listen("logbook_entry", lambda event: logged.append(event.data))
        # No phone chosen: the logbook keeps the descriptions anyway.
        for camera in ("garage", "someone_else"):
            await self.receive(describe("a", "Une personne sonne.", camera=camera),
                               "frigate/tracked_object_update")
        self.assertEqual(logged, [{"name": "Garage", "message": "Une personne sonne.",
                                   "domain": "netvue_local", "entity_id": "camera.garage_netvue"}])
        self.assertEqual(self.sent, [])

    async def test_alerts_outside_the_hours_are_not_sent(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine], alert_start="22:00:00", alert_end="07:00:00")
        for hour, review_id in ((12, "noon"), (23, "night")):
            now = datetime(2026, 12, 9, hour, tzinfo=alerts.dt_util.get_default_time_zone())
            with patch.object(alerts.dt_util, "now", return_value=now):
                await self.receive(review(review_id=review_id))
        self.assertEqual([sent["data"]["tag"] for _, sent in self.sent], ["night"])

    async def test_outside_the_hours_alerts_are_sent_while_nobody_is_home(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine], alert_start="22:00:00", alert_end="07:00:00",
                                 alert_away=True)
        noon = datetime(2026, 12, 9, 12, tzinfo=alerts.dt_util.get_default_time_zone())
        for home, review_id in (("2", "family"), ("0", "away"), ("unknown", "unknown")):
            self.hass.states.async_set("zone.home", home)
            with patch.object(alerts.dt_util, "now", return_value=noon):
                await self.receive(review(review_id=review_id))
        # Within the hours (the night), alerts are sent whoever is home.
        self.hass.states.async_set("zone.home", "2")
        night = noon.replace(hour=23)
        with patch.object(alerts.dt_util, "now", return_value=night):
            await self.receive(review(review_id="night"))
        self.assertEqual([sent["data"]["tag"] for _, sent in self.sent],
                         ["away", "unknown", "night"])

    async def test_the_options_need_both_hours_or_neither(self):
        await self.setup_bridge()
        flow = self.hass.config_entries.options
        result = await flow.async_init(self.bridge_entry.entry_id)
        result = await flow.async_configure(result["flow_id"], {"alert_start": "22:00:00"})
        self.assertEqual(result["errors"]["alert_end"], "alert_hours_incomplete")
        result = await flow.async_configure(
            result["flow_id"], {"alert_start": "22:00:00", "alert_end": "07:00:00"})
        self.assertEqual(result["type"], "create_entry")

    async def test_saving_other_objects_sets_frigate_ai_at_once(self):
        await self.create_entry(name="Garage")
        await self.start_frigate()
        await self.add_frigate_entry()
        mine = self.add_phone("iPhone mtx")
        await self.choose_phones([mine])
        await self.hass.async_block_till_done(wait_background_tasks=True)
        self.assertEqual(self.frigate.requests, [])
        # Saved without reloading the entry: the alerts waiting for the AI go on.
        await self.choose_phones([mine], alert_objects=["person", "car"])
        await self.hass.async_block_till_done(wait_background_tasks=True)
        self.assertEqual([request[:2] for request in self.frigate.requests], [("GET", "config")])

    async def test_unloading_the_bridge_stops_listening(self):
        await self.create_entry(name="Garage")
        self.assertEqual([topic for topic, _ in self.listeners],
                         ["frigate/available", "frigate/reviews", "frigate/events",
                          "frigate/tracked_object_update"])
        await self.hass.config_entries.async_unload(self.bridge_entry.entry_id)
        self.assertEqual(self.listeners, [])

    async def test_without_mqtt_nothing_listens(self):
        with patch.object(alerts.mqtt, "async_wait_for_mqtt_client",
                          AsyncMock(return_value=False)):
            await self.create_entry(name="Garage")
        self.assertEqual(self.listeners, [])

    async def test_without_mqtt_chosen_phones_are_warned_about(self):
        await self.create_entry(name="Garage")
        mine = self.add_phone("iPhone mtx")
        with patch.object(alerts.mqtt, "async_wait_for_mqtt_client",
                          AsyncMock(return_value=False)):
            # No MQTT entry loaded.
            flow = self.hass.config_entries.options
            result = await flow.async_init(self.bridge_entry.entry_id)
            self.assertEqual(result["errors"], {"base": "mqtt_required"})
            # The phones can still be chosen, for when MQTT is set up.
            result = await flow.async_configure(result["flow_id"], {"alert_phones": [mine]})
            self.assertEqual(result["type"], "create_entry")
            with self.assertLogs(alerts.__name__, "WARNING") as logs:
                await self.hass.config_entries.async_reload(self.bridge_entry.entry_id)
                await self.hass.async_block_till_done()
        self.assertEqual(len(logs.output), 1)
        self.assertIn("MQTT", logs.output[0])

    async def test_with_mqtt_the_options_show_no_error(self):
        await self.setup_bridge()
        mqtt_entry = config_entries.ConfigEntry(
            data={}, domain="mqtt", title="MQTT", version=1, minor_version=1, source="user",
            options={}, unique_id=None, discovery_keys={}, subentries_data=(),
        )
        mqtt_entry._async_set_state(self.hass, config_entries.ConfigEntryState.LOADED, None)
        self.hass.config_entries._entries[mqtt_entry.entry_id] = mqtt_entry
        result = await self.hass.config_entries.options.async_init(self.bridge_entry.entry_id)
        self.assertFalse(result["errors"])


class AlertNotificationTests(HassTestCase):
    async def test_only_new_or_promoted_alerts_of_netvue_cameras_become_notifications(self):
        camera = await self.create_entry(name="Entrée")
        entry = camera.entry
        self.assertEqual(alert_notification(self.hass, entry, review("entree"))["title"], "Entrée")
        # Frigate promotes a detection to an alert with an update.
        promoted = review("entree", kind="update", before="detection")
        self.assertEqual(alert_notification(self.hass, entry, promoted)["title"], "Entrée")
        for payload in (
            review("entree", severity="detection"),
            review("entree", severity="detection", kind="update", before="detection"),
            json.dumps({"type": "update", "after": {"camera": "entree", "severity": "alert"}}),
            review("entree", kind="end"),
            review("driveway"),
            "not json",
            json.dumps({"type": "new"}),
            json.dumps({"type": "new", "after": None}),
            json.dumps({"type": "new", "after": {"id": ["x"], "camera": ["entree"],
                                                 "severity": "alert"}}),
            json.dumps([]),
        ):
            with self.subTest(payload=payload):
                self.assertIsNone(alert_notification(self.hass, entry, payload))

    async def test_chosen_cameras_and_objects_filter_the_reviews(self):
        garage = await self.create_entry(name="Garage")
        entry = garage.entry
        jardin = await self.create_entry(host="192.168.10.3", name="Jardin")
        self.hass.config_entries.async_update_entry(entry, options={
            "alert_cameras": [jardin.id], "alert_objects": ["dog"]})
        # A chosen object is sent even when Frigate only lists it as a detection.
        dog = review("jardin", severity="detection", objects=["dog-verified"])
        self.assertEqual(alert_notification(self.hass, entry, dog)["message"], "dog")
        for payload in (
            review("jardin", objects=["person"]),
            review("garage", objects=["dog"]),
        ):
            with self.subTest(payload=payload):
                self.assertIsNone(alert_notification(self.hass, entry, payload))

    async def test_alert_hours_may_span_midnight(self):
        night = {"alert_start": "22:00:00", "alert_end": "07:00:00"}
        day = {"alert_start": "08:00:00", "alert_end": "18:30:00"}
        for options, now, expected in (
            ({}, time(3), True),
            ({"alert_start": "08:00:00", "alert_end": "08:00:00"}, time(3), True),
            (night, time(23), True), (night, time(3), True), (night, time(7), False),
            (night, time(12), False),
            (day, time(8), True), (day, time(18, 29), True), (day, time(18, 30), False),
            (day, time(3), False),
        ):
            with self.subTest(options=options, now=now):
                self.assertEqual(in_alert_hours(options, now), expected)

    async def test_read_description(self):
        for raw, expected in (
            ('{"person": true, "delivery": false, "description": " Une personne sonne. "}',
             ("Une personne sonne.", True, False)),
            ('{"person": false, "delivery": false, "description": "Du brouillard."}',
             ("Du brouillard.", False, False)),
            ('{"person": true, "delivery": true, "description": "Un livreur dépose un colis."}',
             ("Un livreur dépose un colis.", True, True)),
            # Contradictory: a delivery is never withdrawn.
            ('{"person": false, "delivery": true, "description": "Un colis."}',
             ("Un colis.", True, True)),
            # Only real booleans count: a doubt never withdraws nor rings.
            ('{"person": "false", "delivery": "true", "description": "x"}', ("x", True, False)),
            ('{"person": 0, "delivery": 1, "description": "x"}', ("x", True, False)),
            ('{"person": null, "description": "x"}', ("x", True, False)),
            ('{"description": "x"}', ("x", True, False)),
            ('{"person": false, "description": ""}', ("", False, False)),
            # Not the answer (plain text, edited in Frigate, other provider): shown as is.
            ("Aucune personne", ("Aucune personne", True, False)),
            ("Livraison : un colis.", ("Livraison : un colis.", True, False)),
            ('{"person": false}', ('{"person": false}', True, False)),
            ('{"person": false, "description": 3}',
             ('{"person": false, "description": 3}', True, False)),
            ('["a"]', ('["a"]', True, False)),
            ("  ", ("", True, False)),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(read_description(raw, "person"), expected)
        # The verdict on an object is the field named after its label; none without it.
        for raw, label, expected in (
            ('{"person": false, "car": false, "description": "Un reflet."}', "car",
             ("Un reflet.", False, False)),
            ('{"person": false, "delivery": false, "description": "Une voiture."}', "car",
             ("Une voiture.", True, False)),
            ('{"person": false, "description": "Du brouillard."}', None,
             ("Du brouillard.", True, False)),
        ):
            with self.subTest(raw=raw, label=label):
                self.assertEqual(read_description(raw, label), expected)

    async def test_an_alert_without_objects_or_detections_still_notifies(self):
        camera = await self.create_entry(name="Garage")
        notification = alert_notification(self.hass, camera.entry, review(objects=[], detections=[]))
        self.assertEqual(notification["message"], "garage")
        self.assertNotIn("image", notification["data"])
