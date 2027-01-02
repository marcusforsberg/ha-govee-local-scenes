import base64
import unittest
from unittest.mock import patch

from custom_components.govee_light_local import scene_color as module
from custom_components.govee_light_local.scene_color import palette, scene_color


def _scene(data, scene_type=5):
    param = base64.b64encode(bytes.fromhex(data)).decode()
    return {"name": "Test", "code": 22026, "type": scene_type, "param": param}


# Scenes of the H1630
PEACH = _scene("50 13 00 01 01 0f 00 ff 00 64 0e 01 03 ff a0 80 ff f6 d1 ff 60 80")
CHRISTMAS = _scene("50 14 00 01 01 10 00 fa 00 64 0b 32 03 03 ff 00 00 00 ff 00 ff ff 00")
TENSION = _scene("50 15 00 01 01 11 00 fa 00 64 08 5a 01 0c 62 64 00 00 00 00 01 ff 00 00")
NEPTUNE = _scene(
    "50 2c 00 02 01 01 01 64 00 01 23 00 03 15 00 02 09 00 00 ff 00 01 02 06 07 08 09 0a 0b"
    " 03 a0 c3 ff 03 04 05 01 64 02 00 01 ff ff 00 00 00 00"
)


class PaletteTests(unittest.TestCase):
    def test_single_effect(self):
        self.assertEqual(
            palette(PEACH),
            [((255, 160, 128), 1.0), ((255, 246, 209), 1.0), ((255, 96, 128), 1.0)],
        )

    def test_dark_background_is_left_out(self):
        self.assertEqual(palette(TENSION), [((255, 0, 0), 1.0)])

    def test_layers_are_weighted_by_zones(self):
        self.assertEqual(palette(NEPTUNE), [((0, 0, 255), 9.0), ((160, 195, 255), 3.0)])

    def test_unknown_data_has_no_colors(self):
        for name, scene in (
            ("other type", {**PEACH, "type": 2}),
            ("no parameters", {"code": 22, "type": 0, "param": None}),
            ("not base64", {**PEACH, "param": "?"}),
            ("empty", {}),
            ("unknown mode", _scene("50 06 00 01 01 02 00 fa 00")),
        ):
            with self.subTest(name=name):
                self.assertEqual(palette(scene), [])

    def test_cut_data_never_raises(self):
        for scene in (PEACH, CHRISTMAS, TENSION, NEPTUNE):
            data = base64.b64decode(scene["param"])
            for size in range(len(data)):
                self.assertEqual(palette(_scene(data[:size].hex())), [])


class SceneColorTests(unittest.TestCase):
    def test_related_colors_are_blended(self):
        self.assertEqual(scene_color("H1630", PEACH), (255, 180, 161))

    def test_mixed_colors_have_no_single_color(self):
        self.assertIsNone(scene_color("H1630", CHRISTMAS))

    def test_built_in_scene_uses_the_table_of_its_model(self):
        scene = {"code": 52, "type": 0, "param": None}
        with patch.dict(module.BUILT_IN_COLORS, {("H1630", 52): (255, 120, 20)}):
            self.assertEqual(scene_color("H1630", scene), (255, 120, 20))
            self.assertIsNone(scene_color("H6076", scene))


if __name__ == "__main__":
    unittest.main()
