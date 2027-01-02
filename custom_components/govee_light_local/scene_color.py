"""Work out which color describes a scene, from the palette in its parameters."""

from __future__ import annotations

import base64
import binascii
import colorsys
import math
from typing import Any

type Rgb = tuple[int, int, int]
type Palette = list[tuple[Rgb, float]]

# Colors of scenes that the light has built in, the library has no palette for
# those. Keyed by model and scene code.
BUILT_IN_COLORS: dict[tuple[str, int], Rgb] = {}

DIY_SCENE = 5
DIY_MARKER = 0x50
SINGLE_EFFECT = 1
LAYERED_EFFECT = 2
# Position of the color count in the parameters of a single effect, per effect mode
COUNT_OFFSETS = {
    0x01: 3,
    0x04: 1,
    0x06: 2,
    0x07: 3,
    0x0B: 2,
    0x0D: 5,
    0x0E: 1,
    0x0F: 3,
}
SPARKLE_MODE = 0x08
SPOT_MODE = 0x0D
GAMMA = 2.2
# Darker colors only fade the animation out, they are not seen as a color
MIN_LEVEL = 40
# 1 means that all colors share one hue, 0 that they are spread over the color wheel
MIN_HUE_AGREEMENT = 0.7


def _rgb(data: bytes) -> Rgb:
    if len(data) != 3:
        raise ValueError
    return data[0], data[1], data[2]


def _u16(data: bytes, pos: int) -> int:
    return data[pos] | data[pos + 1] << 8


def _colors(data: bytes, count_at: int) -> list[Rgb]:
    triples = data[count_at + 1 :]
    if len(triples) != 3 * data[count_at]:
        raise ValueError
    return [_rgb(triples[i : i + 3]) for i in range(0, len(triples), 3)]


def _single_palette(data: bytes) -> Palette:
    body = data[7:]
    if len(body) != _u16(data, 5):
        raise ValueError
    mode, params = body[3], body[4:]
    if mode == SPARKLE_MODE:
        # Sparkles on a background, which covers about half of the light
        sparkles = _colors(params, 9)
        return [(_rgb(params[5:8]), 1.0), *((color, 1 / len(sparkles)) for color in sparkles)]
    if mode not in COUNT_OFFSETS:
        raise ValueError
    colors = _colors(params, COUNT_OFFSETS[mode])
    if mode == SPOT_MODE:
        colors.append(_rgb(params[1:4]))
    return [(color, 1.0) for color in colors]


def _layered_palette(data: bytes) -> Palette:
    colors: Palette = []
    pos = 10
    for _ in range(data[9]):
        size = _u16(data, pos)
        layer = data[pos + 2 : pos + 2 + size]
        pos += 2 + size
        at = 4
        for _ in range(layer[3]):
            # Each color comes with the list of zones that it lights
            zones = layer[at]
            colors.append((_rgb(layer[at + 1 : at + 4]), float(zones)))
            at += 4 + zones
        if at != 3 + _u16(layer, 1):
            raise ValueError
    if pos != len(data):
        raise ValueError
    background = _rgb(data[4:7])
    lit = sum(zones for _, zones in colors)
    return [*colors, (background, max(1.0, 12 - lit))]


def palette(scene: dict[str, Any]) -> Palette:
    """Return the colors of a scene with their weights, empty if they are not known."""

    if scene.get("type") != DIY_SCENE or not scene.get("param"):
        return []
    try:
        data = base64.b64decode(scene["param"])
        if data[0] != DIY_MARKER or _u16(data, 1) != len(data) - 3:
            return []
        if data[3] == SINGLE_EFFECT:
            colors = _single_palette(data)
        elif data[3] == LAYERED_EFFECT:
            colors = _layered_palette(data)
        else:
            return []
    except binascii.Error, IndexError, ValueError:
        return []
    return [(color, weight) for color, weight in colors if weight and max(color) >= MIN_LEVEL]


def _hue_agreement(colors: Palette) -> float:
    x = y = total = 0.0
    for color, weight in colors:
        hue, saturation, _ = colorsys.rgb_to_hsv(*(level / 255 for level in color))
        x += weight * saturation * math.cos(2 * math.pi * hue)
        y += weight * saturation * math.sin(2 * math.pi * hue)
        total += weight * saturation
    return math.hypot(x, y) / total if total else 1.0


def scene_color(sku: str, scene: dict[str, Any]) -> Rgb | None:
    """Return the blended color of a scene, or None if no single color describes it."""

    if color := BUILT_IN_COLORS.get((sku.upper(), scene.get("code", 0))):
        return color
    colors = palette(scene)
    if not colors or _hue_agreement(colors) < MIN_HUE_AGREEMENT:
        return None
    total = sum(weight for _, weight in colors)
    mix = [
        sum((color[i] / 255) ** GAMMA * weight for color, weight in colors) / total
        for i in range(3)
    ]
    red, green, blue = (round(255 * (level / max(mix)) ** (1 / GAMMA)) for level in mix)
    return red, green, blue
