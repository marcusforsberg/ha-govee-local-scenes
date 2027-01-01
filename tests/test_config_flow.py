import asyncio
from types import SimpleNamespace
from typing import Any, cast
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from custom_components.govee_light_local import config_flow
from custom_components.govee_light_local.config_flow import GoveeLightLocalConfigFlow, _parse_hosts
from custom_components.govee_light_local.const import CONF_HOSTS


def _flow():
    flow = GoveeLightLocalConfigFlow()
    flow.hass = cast(Any, MagicMock())
    flow.context = cast(Any, {"source": "user"})
    flow.flow_id = "test"
    flow.handler = "govee_light_local"
    return flow


def _submit(flow, hosts, found=True):
    has_devices = AsyncMock(return_value=found)
    with (
        patch.object(config_flow, "_async_has_devices", has_devices),
        patch.object(GoveeLightLocalConfigFlow, "_async_current_entries", return_value=[]),
    ):
        return asyncio.run(flow.async_step_user({CONF_HOSTS: hosts})), has_devices


class ParseHostsTests(unittest.TestCase):
    def test_strips_blanks_and_duplicates(self):
        self.assertEqual(
            _parse_hosts([" 192.168.1.10 ", "", "192.168.1.10", "192.168.1.11"]),
            ["192.168.1.10", "192.168.1.11"],
        )

    def test_refuses_anything_but_ipv4(self):
        for value in ("lamp.local", "192.168.1.256", "::1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                _parse_hosts([value])


class UserStepTests(unittest.TestCase):
    def test_hosts_are_searched_and_saved(self):
        result, has_devices = _submit(_flow(), ["192.168.1.10"])

        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["data"], {CONF_HOSTS: ["192.168.1.10"]})
        self.assertEqual(has_devices.call_args.args[1], ["192.168.1.10"])

    def test_hosts_are_optional(self):
        result, _ = _submit(_flow(), [])

        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["data"], {CONF_HOSTS: []})

    def test_form_comes_back_when_nothing_is_found(self):
        result, _ = _submit(_flow(), ["192.168.1.10"], found=False)

        self.assertEqual(result["type"], "form")
        self.assertEqual(result["errors"], {"base": "no_devices_found"})

    def test_invalid_host_is_not_searched(self):
        result, has_devices = _submit(_flow(), ["lamp"])

        self.assertEqual(result["errors"], {CONF_HOSTS: "invalid_host"})
        has_devices.assert_not_called()


class ReconfigureStepTests(unittest.TestCase):
    def test_hosts_are_replaced(self):
        flow = _flow()
        entry = SimpleNamespace(data={})
        with (
            patch.object(GoveeLightLocalConfigFlow, "_get_reconfigure_entry", return_value=entry),
            patch.object(GoveeLightLocalConfigFlow, "async_update_reload_and_abort") as update,
        ):
            asyncio.run(flow.async_step_reconfigure({CONF_HOSTS: ["192.168.1.10"]}))

        update.assert_called_once_with(entry, data={CONF_HOSTS: ["192.168.1.10"]})


if __name__ == "__main__":
    unittest.main()
