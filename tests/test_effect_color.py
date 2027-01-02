import asyncio
from types import SimpleNamespace
from typing import Any, cast
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from govee_local_api.light_capabilities import GOVEE_LIGHT_CAPABILITIES

from custom_components.govee_light_local.light import GoveeLight
from homeassistant.components.light import ColorMode
from homeassistant.helpers.restore_state import RestoredExtraData

PEACH = {
    "name": "Peach",
    "code": 22026,
    "type": 5,
    "param": "UBMAAQEPAP8AZA4BA/+ggP/20f9ggA==",
}
RAINBOW = {"name": "Rainbow", "code": 22, "type": 0, "param": None}
PEACH_COLOR = (255, 180, 161)
OLD_COLOR = (0, 0, 255)


def _light(rgb=OLD_COLOR, temperature=0):
    device = SimpleNamespace(
        fingerprint="AA:BB",
        sku="H1630",
        ip="192.168.1.10",
        on=True,
        brightness=80,
        rgb_color=rgb,
        temperature_color=temperature,
        capabilities=GOVEE_LIGHT_CAPABILITIES["H1630"],
        transport=MagicMock(is_closing=MagicMock(return_value=False)),
        set_update_callback=MagicMock(),
    )
    light = GoveeLight(
        cast(Any, AsyncMock()), cast(Any, device), {"Peach": PEACH, "Rainbow": RAINBOW}
    )
    return light, device


def _turn_on(light, **kwargs):
    with patch.object(GoveeLight, "async_write_ha_state"):
        asyncio.run(light.async_turn_on(**kwargs))


def _report(light, device, rgb, temperature=0):
    device.rgb_color, device.temperature_color = rgb, temperature
    with patch.object(GoveeLight, "async_write_ha_state"):
        light._update_callback(device)


def _restore(light, data):
    extra = RestoredExtraData(data)
    with patch.object(GoveeLight, "async_get_last_extra_data", AsyncMock(return_value=extra)):
        asyncio.run(light._async_restore_effect())


class EffectColorTests(unittest.TestCase):
    def test_effect_color_is_shown_and_survives_reports(self):
        light, device = _light()
        _turn_on(light, effect="Peach")
        _report(light, device, OLD_COLOR)

        attributes = light.state_attributes
        self.assertEqual(attributes["color_mode"], ColorMode.RGB)
        self.assertEqual(attributes["rgb_color"], PEACH_COLOR)
        self.assertEqual(attributes["effect"], "Peach")

    def test_effect_without_color_hides_the_old_color(self):
        light, _ = _light()
        _turn_on(light, effect="Rainbow")

        attributes = light.state_attributes
        self.assertEqual(attributes["color_mode"], ColorMode.BRIGHTNESS)
        self.assertEqual(attributes["brightness"], 204)
        self.assertIsNone(attributes["rgb_color"])

    def test_effect_started_from_white(self):
        light, device = _light(temperature=3000)
        _turn_on(light, effect="Peach")
        _report(light, device, (0, 0, 0), 3000)

        self.assertEqual(light.rgb_color, PEACH_COLOR)
        self.assertEqual(light.color_mode, ColorMode.RGB)

    def test_effect_started_before_the_first_report(self):
        light, device = _light(rgb=(0, 0, 0))
        _turn_on(light, effect="Peach")
        _report(light, device, OLD_COLOR)
        self.assertEqual(light.rgb_color, PEACH_COLOR)

        _report(light, device, (9, 9, 9))
        self.assertEqual(light.rgb_color, (9, 9, 9))

    def test_color_picked_elsewhere_replaces_the_effect_color(self):
        light, device = _light()
        _turn_on(light, effect="Peach")
        _report(light, device, (0, 255, 0))

        self.assertEqual(light.rgb_color, (0, 255, 0))
        self.assertIsNone(light.extra_restore_state_data.as_dict()["effect"])

    def test_picking_a_color_ends_the_effect(self):
        light, device = _light()
        _turn_on(light, effect="Peach")
        _turn_on(light, rgb_color=(1, 2, 3))
        _report(light, device, (1, 2, 3))

        self.assertIsNone(light.effect)
        self.assertEqual(light.rgb_color, (1, 2, 3))

    def test_none_restores_the_color_from_before_the_effects(self):
        light, _ = _light()
        _turn_on(light, effect="Peach")
        _turn_on(light, effect="Rainbow")
        _turn_on(light, effect="none")

        set_color = cast(Any, light.coordinator).set_rgb_color
        set_color.assert_awaited_once_with(light._device, *OLD_COLOR)


class RestoreTests(unittest.TestCase):
    def test_effect_comes_back_after_a_restart(self):
        before, _ = _light()
        _turn_on(before, effect="Peach")
        stored = before.extra_restore_state_data.as_dict()

        after, device = _light(rgb=(0, 0, 0))
        _restore(after, stored)
        _report(after, device, OLD_COLOR)

        self.assertEqual(after.effect, "Peach")
        self.assertEqual(after.rgb_color, PEACH_COLOR)

    def test_color_changed_during_the_restart_wins(self):
        light, device = _light(rgb=(0, 0, 0))
        _restore(light, {"effect": "Peach", "rgb_color": list(OLD_COLOR)})
        _report(light, device, (0, 255, 0))

        self.assertEqual(light.rgb_color, (0, 255, 0))

    def test_unknown_or_missing_effect_is_ignored(self):
        for effect in (None, "Gone"):
            with self.subTest(effect=effect):
                light, _ = _light()
                _restore(light, {"effect": effect})
                self.assertIsNone(light.effect)
                self.assertEqual(light.rgb_color, OLD_COLOR)


if __name__ == "__main__":
    unittest.main()
