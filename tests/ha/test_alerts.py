"""Frigate alerts of the Netvue cameras sent to the phones chosen on the bridge."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from homeassistant import config_entries
from homeassistant.core import ServiceCall

from custom_components.netvue_local import alerts
from custom_components.netvue_local.alerts import alert_notification
from harness import HassTestCase


def review(camera="garage", severity="alert", kind="new", before=None, **data):
    return json.dumps({"type": kind, "before": {"severity": before or severity}, "after": {
        "id": "1733-abc", "camera": camera, "severity": severity,
        "data": {"objects": ["person"], "detections": ["1733.5-xyz"], **data},
    }})


class AlertsTests(HassTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.sent: list[tuple[str, dict]] = []
        self.listeners = []

        async def subscribe(_hass, topic, listener):
            self.assertEqual(topic, "frigate/reviews")
            self.listeners.append(listener)

            # Adding a camera reloads the entry, which subscribes again.
            return lambda: self.listeners.remove(listener)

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

    async def choose_phones(self, phones: list[str]) -> dict:
        flow = self.hass.config_entries.options
        result = await flow.async_init(self.bridge_entry.entry_id)
        self.assertEqual(result["step_id"], "init")
        options = result["data_schema"].schema
        selector = next(iter(options.values())).config
        result = await flow.async_configure(result["flow_id"], {"alert_phones": phones})
        self.assertEqual(result["type"], "create_entry")
        return selector

    async def receive(self, payload: str) -> None:
        for listener in self.listeners:
            listener(SimpleNamespace(payload=payload))
        await self.hass.async_block_till_done()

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
                     "image": "/api/frigate/notifications/1733.5-xyz/snapshot.jpg"},
        }
        self.assertEqual(sorted(self.sent, key=lambda sent: sent[0]),
                         [(mine, expected), (other, expected)])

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

    async def test_unloading_the_bridge_stops_listening(self):
        await self.create_entry(name="Garage")
        self.assertEqual(len(self.listeners), 1)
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
        self.assertEqual(alert_notification(entry, review("entree"))["title"], "Entrée")
        # Frigate promotes a detection to an alert with an update.
        promoted = review("entree", kind="update", before="detection")
        self.assertEqual(alert_notification(entry, promoted)["title"], "Entrée")
        for payload in (
            review("entree", severity="detection"),
            review("entree", kind="update"),
            review("entree", severity="detection", kind="update", before="detection"),
            json.dumps({"type": "update", "after": {"camera": "entree", "severity": "alert"}}),
            review("entree", kind="end"),
            review("driveway"),
            "not json",
            json.dumps({"type": "new"}),
            json.dumps({"type": "new", "after": None}),
            json.dumps([]),
        ):
            with self.subTest(payload=payload):
                self.assertIsNone(alert_notification(entry, payload))

    async def test_an_alert_without_objects_or_detections_still_notifies(self):
        camera = await self.create_entry(name="Garage")
        notification = alert_notification(camera.entry, review(objects=[], detections=[]))
        self.assertEqual(notification["message"], "garage")
        self.assertNotIn("image", notification["data"])
