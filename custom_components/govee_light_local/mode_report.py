"""Ask a light which scene it plays, and read the answer.

devStatus, the documented status request, does not say anything about scenes.
Lights know a second request, status, that can carry the frames of their
Bluetooth protocol. The frame that starts with AA 05 holds the mode of the
light, and in scene mode also the code of the scene.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable
import json
import logging
from typing import Any, NamedTuple, override

from govee_local_api import GoveeController

_LOGGER = logging.getLogger(__name__)

FRAME_SIZE = 20
MODE_HEADER = b"\xaa\x05"
SCENE_MODE = 0x04
REPLY_COMMANDS = ("status", "ptReal")


def _frame(data: bytes) -> bytes:
    body = data.ljust(FRAME_SIZE - 1, b"\0")
    checksum = 0
    for byte in body:
        checksum ^= byte
    return body + bytes([checksum])


# Both only read. Which one a light answers depends on its firmware.
MODE_REQUESTS = tuple(
    json.dumps({"msg": message}).encode()
    for message in (
        {"cmd": "status", "data": {}},
        {
            "cmd": "ptReal",
            "data": {"command": [base64.b64encode(_frame(b"\xaa\x05\x01")).decode()]},
        },
    )
)


class ModeReport(NamedTuple):
    """The mode of a light, with the scene code if it plays a scene."""

    mode: int
    scene_code: int | None


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []


def parse_mode(data: bytes) -> ModeReport | None:
    """Return the mode in a reply, None if the reply does not hold one."""

    try:
        message = json.loads(data)["msg"]
        if message["cmd"] not in REPLY_COMMANDS:
            return None
        texts = _strings(message["data"])
    except KeyError, TypeError, ValueError:
        return None
    for text in texts:
        try:
            raw = base64.b64decode(text, validate=True)
        except binascii.Error, ValueError:
            continue
        for at in range(0, len(raw), FRAME_SIZE):
            frame = raw[at : at + FRAME_SIZE]
            if (
                len(frame) == FRAME_SIZE
                and frame.startswith(MODE_HEADER)
                and frame == _frame(frame[:-1])
            ):
                mode = frame[2]
                code = frame[3] | frame[4] << 8 if mode == SCENE_MODE else None
                return ModeReport(mode, code)
    return None


class ModeReportController(GoveeController):
    """Controller that also passes on the mode that lights report."""

    mode_callback: Callable[[str, ModeReport], None] | None = None

    @override
    async def _handle_datagram_received(self, data: bytes, addr: Any, protocol: Any) -> None:
        if b'"status"' in data or b'"ptReal"' in data:
            _LOGGER.debug("Mode reply from %s: %r", addr[0], data)
            report = parse_mode(data)
            if report and self.mode_callback:
                self.mode_callback(addr[0], report)
            return
        await super()._handle_datagram_received(data, addr, protocol)
