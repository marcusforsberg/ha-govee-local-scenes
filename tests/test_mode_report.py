import asyncio
import base64
import json
from types import SimpleNamespace
from typing import Any, cast
import unittest
from unittest.mock import MagicMock, patch

from custom_components.govee_light_local.const import MODE_REQUEST_LIMIT
from custom_components.govee_light_local.coordinator import GoveeLocalApiCoordinator
from custom_components.govee_light_local.light import GoveeLight
from custom_components.govee_light_local.mode_report import (
    MODE_REQUESTS,
    ModeReport,
    ModeReportController,
    parse_mode,
)
from tests.test_effect_color import OLD_COLOR, PEACH_COLOR, _light, _turn_on

PEACH_REPORT = ModeReport(4, 22026)
COLOR_REPORT = ModeReport(0x15, None)


def _reply(*frames, cmd="status", field="pt"):
    encoded = []
    for frame in frames:
        data = bytes.fromhex(frame).ljust(19, b"\0")
        checksum = 0
        for byte in data:
            checksum ^= byte
        encoded.append(base64.b64encode(data + bytes([checksum])).decode())
    data = {field: {"command": encoded}} if field == "op" else {field: encoded}
    return json.dumps({"msg": {"cmd": cmd, "data": data}}).encode()


class ParseTests(unittest.TestCase):
    def test_scene_is_found_in_every_shape(self):
        for cmd, field in (("status", "pt"), ("status", "op"), ("ptReal", "command")):
            with self.subTest(cmd=cmd, field=field):
                reply = _reply("aa 04 50", "aa 05 04 0a 56", cmd=cmd, field=field)
                self.assertEqual(parse_mode(reply), PEACH_REPORT)

    def test_frames_joined_in_one_string(self):
        frames = json.loads(_reply("aa 04 50", "aa 05 04 0a 56"))["msg"]["data"]["pt"]
        joined = base64.b64encode(b"".join(base64.b64decode(f) for f in frames)).decode()
        reply = json.dumps({"msg": {"cmd": "status", "data": {"pt": joined}}}).encode()
        self.assertEqual(parse_mode(reply), PEACH_REPORT)

    def test_color_mode_has_no_scene(self):
        self.assertEqual(parse_mode(_reply("aa 05 15 01")), COLOR_REPORT)

    def test_other_replies_are_ignored(self):
        for data in (
            b"",
            b"noise",
            b'{"msg": {"cmd": "status"}}',
            b'{"msg": {"cmd": "status", "data": {"pt": "?"}}}',
            b'{"msg": {"cmd": "status", "data": {"pt": "qgUECg=="}}}',
            _reply("aa 04 50"),
            _reply("aa 05 04 0a 56", cmd="devStatus"),
        ):
            with self.subTest(data=data):
                self.assertIsNone(parse_mode(data))

    def test_requests_only_read(self):
        frame = base64.b64decode(json.loads(MODE_REQUESTS[1])["msg"]["data"]["command"][0])
        self.assertEqual(frame.hex(), "aa0501" + "00" * 16 + "ae")


class ControllerTests(unittest.TestCase):
    def test_mode_replies_are_passed_on_and_others_handled_as_before(self):
        controller = object.__new__(ModeReportController)
        controller.mode_callback = MagicMock()
        parent = "govee_local_api.GoveeController._handle_datagram_received"
        with patch(parent) as handle:
            asyncio.run(
                controller._handle_datagram_received(
                    _reply("aa 05 04 0a 56"), ("192.168.1.10", 1), None
                )
            )
            handle.assert_not_called()
            status = b'{"msg": {"cmd": "devStatus", "data": {}}}'
            asyncio.run(controller._handle_datagram_received(status, ("192.168.1.10", 1), None))
            handle.assert_called_once()
        controller.mode_callback.assert_called_once_with("192.168.1.10", PEACH_REPORT)


class RequestTests(unittest.TestCase):
    def setUp(self):
        transport = MagicMock(is_closing=MagicMock(return_value=False))
        self.device = SimpleNamespace(fingerprint="AA", ip="192.168.1.10", transport=transport)
        self.coordinator = object.__new__(GoveeLocalApiCoordinator)
        self.coordinator._controllers = [cast(Any, SimpleNamespace(devices=[self.device]))]
        self.coordinator._mode_callbacks = {}
        self.coordinator._mode_requests = {}

    def test_silent_light_is_left_alone(self):
        for _ in range(MODE_REQUEST_LIMIT + 5):
            self.coordinator._request_modes()
        self.assertEqual(
            self.device.transport.sendto.call_count, MODE_REQUEST_LIMIT * len(MODE_REQUESTS)
        )

    def test_answering_light_is_asked_again(self):
        received = MagicMock()
        self.coordinator.set_mode_callback(cast(Any, self.device), received)
        for _ in range(MODE_REQUEST_LIMIT + 5):
            self.coordinator._request_modes()
            self.coordinator._mode_reported("192.168.1.10", PEACH_REPORT)
        self.assertEqual(
            self.device.transport.sendto.call_count,
            (MODE_REQUEST_LIMIT + 5) * len(MODE_REQUESTS),
        )
        received.assert_called_with(PEACH_REPORT)


class LightTests(unittest.TestCase):
    def setUp(self):
        self.light, _ = _light()
        patcher = patch.object(GoveeLight, "async_write_ha_state")
        self.write = patcher.start()
        self.addCleanup(patcher.stop)

    def _settle(self):
        self.light._last_command = float("-inf")

    def test_scene_from_the_app_is_shown(self):
        self.light._mode_callback(PEACH_REPORT)

        self.assertEqual(self.light.effect, "Peach")
        self.assertEqual(self.light.rgb_color, PEACH_COLOR)
        self.write.assert_called_once()

    def test_scene_ended_in_the_app_is_cleared(self):
        self.light._mode_callback(PEACH_REPORT)
        self.light._mode_callback(COLOR_REPORT)

        self.assertIsNone(self.light.effect)
        self.assertEqual(self.light.rgb_color, OLD_COLOR)

    def test_own_effect_is_kept_if_the_light_never_reports_it(self):
        _turn_on(self.light, effect="Peach")
        self._settle()
        self.light._mode_callback(COLOR_REPORT)

        self.assertEqual(self.light.effect, "Peach")

    def test_report_right_after_a_command_is_ignored(self):
        _turn_on(self.light, effect="Rainbow")
        self.light._mode_callback(PEACH_REPORT)
        self.assertEqual(self.light.effect, "Rainbow")

        self._settle()
        self.light._mode_callback(PEACH_REPORT)
        self.assertEqual(self.light.effect, "Peach")

    def test_unknown_scene_ends_a_reported_effect(self):
        self.light._mode_callback(PEACH_REPORT)
        self.light._mode_callback(ModeReport(4, 1))

        self.assertIsNone(self.light.effect)


if __name__ == "__main__":
    unittest.main()
