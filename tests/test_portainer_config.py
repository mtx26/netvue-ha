"""Vérifie les réglages de la stack Portainer : pont et Frigate."""

import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def load_stack() -> dict:
    return yaml.safe_load((ROOT / "deployment/go-stack.yaml").read_text())


class PortainerConfigTest(unittest.TestCase):
    def test_stack_runs_the_bridge_and_frigate_only(self):
        self.assertEqual(set(load_stack()["services"]), {"netvue-bridge", "frigate-init", "frigate"})

    def test_bridge_keeps_container_security_settings(self):
        bridge = load_stack()["services"]["netvue-bridge"]
        self.assertEqual(bridge["user"], "10001:10001")
        self.assertTrue(bridge["read_only"])
        self.assertEqual(bridge["cap_drop"], ["ALL"])
        self.assertNotIn("ports", bridge)
        # Only the saved camera list (hosts and stream names, no secret).
        self.assertEqual(bridge["volumes"], ["netvue-bridge-data:/data"])
        self.assertEqual(bridge["environment"]["NETVUE_CAMERAS_FILE"], "/data/cameras.json")
        self.assertEqual(bridge["deploy"]["restart_policy"]["condition"], "any")
        self.assertNotIn("max_attempts", bridge["deploy"]["restart_policy"])
        self.assertEqual(bridge["networks"], ["host"])
        self.assertEqual(bridge["command"][0], "serve")

    def test_services_share_the_home_assistant_node(self):
        services = load_stack()["services"]
        placements = {name: service["deploy"]["placement"] for name, service in services.items()}
        self.assertEqual(len({repr(placement) for placement in placements.values()}), 1, placements)

    def test_frigate_starts_only_on_the_stack_configuration(self):
        stack = load_stack()
        frigate, init = stack["services"]["frigate"], stack["services"]["frigate-init"]
        self.assertEqual(frigate["networks"], ["host"])
        self.assertNotIn("ports", frigate)
        # Frigate's defaults bind 8554 (the bridge) and 5000: it waits for the stack configuration.
        self.assertIn("exec /init", frigate["entrypoint"][2])
        config = init["entrypoint"][2]
        self.assertIn("[ -s /config/config.yml ] && exit 0", config)
        # Only 8971 (TLS and login) and 8555 (WebRTC) may be reachable from the LAN.
        for setting in ('internal: "127.0.0.1:5005"', 'listen: "127.0.0.1:1984"',
                        'listen: "127.0.0.1:8564"', "cameras: {}"):
            self.assertIn(setting, config)
        # The image's healthcheck polls 5000; Swarm kills the task when it fails.
        self.assertIn("http://127.0.0.1:5005/api/version", frigate["healthcheck"]["test"][1])
        self.assertIn("frigate-config", stack["volumes"])
        self.assertIn("frigate-media", stack["volumes"])


if __name__ == "__main__":
    unittest.main()
