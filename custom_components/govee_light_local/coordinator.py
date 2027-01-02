"""Coordinator for Govee light local."""

import asyncio
from collections.abc import Callable
import logging
from typing import override

from govee_local_api import GoveeDevice

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    CONF_DISCOVERY_INTERVAL_DEFAULT,
    CONF_LISTENING_PORT_DEFAULT,
    CONF_MULTICAST_ADDRESS_DEFAULT,
    CONF_TARGET_PORT_DEFAULT,
    MODE_REQUEST_LIMIT,
    SCAN_INTERVAL,
)
from .mode_report import MODE_REQUESTS, ModeReport, ModeReportController
from .scene_library import LAN_PORT

_LOGGER = logging.getLogger(__name__)

type GoveeLocalConfigEntry = ConfigEntry[GoveeLocalApiCoordinator]


class GoveeLocalApiCoordinator(DataUpdateCoordinator[list[GoveeDevice]]):
    """Govee light local coordinator."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: GoveeLocalConfigEntry,
        source_ips: set[str],
        hosts: list[str],
    ) -> None:
        """Initialize my coordinator."""
        super().__init__(
            hass=hass,
            logger=_LOGGER,
            config_entry=config_entry,
            name="GoveeLightLocalApi",
            update_interval=SCAN_INTERVAL,
        )

        self._mode_callbacks: dict[str, Callable[[ModeReport], None]] = {}
        self._mode_requests: dict[str, int] = {}
        self._controllers: list[ModeReportController] = [
            ModeReportController(
                loop=hass.loop,
                logger=_LOGGER,
                listening_addresses=source_ip,
                broadcast_address=CONF_MULTICAST_ADDRESS_DEFAULT,
                broadcast_port=CONF_TARGET_PORT_DEFAULT,
                listening_port=CONF_LISTENING_PORT_DEFAULT,
                discovery_enabled=True,
                discovery_interval=CONF_DISCOVERY_INTERVAL_DEFAULT,
                update_enabled=False,
            )
            for source_ip in source_ips
        ]
        for controller in self._controllers:
            controller.mode_callback = self._mode_reported
            for host in hosts:
                controller.add_device_to_discovery_queue(host)

    async def start(self) -> None:
        """Start the Govee coordinator."""

        for controller in self._controllers:
            await controller.start()
            controller.send_update_message()

    async def set_discovery_callback(self, callback: Callable[[GoveeDevice, bool], bool]) -> None:
        """Set discovery callback for automatic Govee light discovery."""

        for controller in self._controllers:
            controller.set_device_discovered_callback(callback)

    def set_mode_callback(
        self, device: GoveeDevice, callback: Callable[[ModeReport], None] | None
    ) -> None:
        """Set the callback for the mode that a light reports."""

        if callback:
            self._mode_callbacks[device.fingerprint] = callback
        else:
            self._mode_callbacks.pop(device.fingerprint, None)

    def _mode_reported(self, ip: str, report: ModeReport) -> None:
        for device in self.devices:
            if device.ip == ip:
                self._mode_requests[device.fingerprint] = 0
                if callback := self._mode_callbacks.get(device.fingerprint):
                    callback(report)

    def _request_modes(self) -> None:
        for device in self.devices:
            requests = self._mode_requests.get(device.fingerprint, 0)
            transport = device.transport
            if requests >= MODE_REQUEST_LIMIT or transport is None or transport.is_closing():
                continue
            self._mode_requests[device.fingerprint] = requests + 1
            for request in MODE_REQUESTS:
                transport.sendto(request, (device.ip, LAN_PORT))

    def cleanup(self) -> list[asyncio.Event]:
        """Stop and cleanup the coordinator."""

        return [controller.cleanup() for controller in self._controllers]

    async def turn_on(self, device: GoveeDevice) -> None:
        """Turn on the light."""
        await device.turn_on()

    async def turn_off(self, device: GoveeDevice) -> None:
        """Turn off the light."""
        await device.turn_off()

    async def set_brightness(self, device: GoveeDevice, brightness: int) -> None:
        """Set light brightness."""
        await device.set_brightness(brightness)

    async def set_rgb_color(self, device: GoveeDevice, red: int, green: int, blue: int) -> None:
        """Set light RGB color."""
        await device.set_rgb_color(red, green, blue)

    async def set_temperature(self, device: GoveeDevice, temperature: int) -> None:
        """Set light color in kelvin."""
        await device.set_temperature(temperature)

    async def set_scene(self, device: GoveeDevice, scene: str) -> None:
        """Set light scene."""
        await device.set_scene(scene)

    @property
    def devices(self) -> list[GoveeDevice]:
        """Return a list of discovered Govee devices."""

        devices: list[GoveeDevice] = []
        for controller in self._controllers:
            devices = devices + controller.devices
        return devices

    @override
    async def _async_update_data(self) -> list[GoveeDevice]:
        for controller in self._controllers:
            controller.send_update_message()
        self._request_modes()
        return self.devices
