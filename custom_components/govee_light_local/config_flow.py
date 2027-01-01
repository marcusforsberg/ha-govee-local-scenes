"""Config flow for Govee light local."""

import asyncio
from contextlib import suppress
from ipaddress import IPv4Address
import logging
from typing import Any

from govee_local_api import GoveeController
import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig

from . import async_get_source_ips
from .const import (
    CONF_HOSTS,
    CONF_LISTENING_PORT_DEFAULT,
    CONF_MULTICAST_ADDRESS_DEFAULT,
    CONF_TARGET_PORT_DEFAULT,
    DISCOVERY_TIMEOUT,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

DATA_SCHEMA = vol.Schema(
    {vol.Optional(CONF_HOSTS, default=[]): TextSelector(TextSelectorConfig(multiple=True))}
)


async def _async_discover(hass: HomeAssistant, adapter_ip: str, hosts: list[str]) -> bool:
    controller: GoveeController = GoveeController(
        loop=hass.loop,
        logger=_LOGGER,
        listening_addresses=adapter_ip,
        broadcast_address=CONF_MULTICAST_ADDRESS_DEFAULT,
        broadcast_port=CONF_TARGET_PORT_DEFAULT,
        listening_port=CONF_LISTENING_PORT_DEFAULT,
        discovery_enabled=True,
        discovery_interval=1,
        update_enabled=False,
    )
    for host in hosts:
        controller.add_device_to_discovery_queue(host)

    try:
        _LOGGER.debug("Starting discovery with IP %s", adapter_ip)
        await controller.start()
    except OSError as ex:
        _LOGGER.error("Start failed on IP %s, errno: %d", adapter_ip, ex.errno)
        return False

    try:
        async with asyncio.timeout(delay=DISCOVERY_TIMEOUT):
            while not controller.devices:
                await asyncio.sleep(delay=1)
    except TimeoutError:
        _LOGGER.debug("No devices found with IP %s", adapter_ip)

    devices_count = len(controller.devices)
    cleanup_complete: asyncio.Event = controller.cleanup()
    with suppress(TimeoutError):
        await asyncio.wait_for(cleanup_complete.wait(), 1)

    return devices_count > 0


async def _async_has_devices(hass: HomeAssistant, hosts: list[str]) -> bool:
    """Return if there are devices that can be discovered."""

    source_ips = await async_get_source_ips(hass)
    results = await asyncio.gather(*[_async_discover(hass, ip, hosts) for ip in source_ips])

    return any(results)


def _parse_hosts(values: list[str]) -> list[str]:
    """Return the unique IPv4 addresses, raise ValueError if one is invalid."""

    return list(dict.fromkeys(str(IPv4Address(value.strip())) for value in values if value.strip()))


class GoveeLightLocalConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the setup of Govee light local."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Look for lights on the network and at the given IP addresses."""

        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                hosts = _parse_hosts(user_input.get(CONF_HOSTS, []))
            except ValueError:
                errors[CONF_HOSTS] = "invalid_host"
            else:
                if await _async_has_devices(self.hass, hosts):
                    return self.async_create_entry(
                        title="Govee light local", data={CONF_HOSTS: hosts}
                    )
                errors["base"] = "no_devices_found"

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(DATA_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the IP addresses, the reload then looks for the lights."""

        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                hosts = _parse_hosts(user_input.get(CONF_HOSTS, []))
            except ValueError:
                errors[CONF_HOSTS] = "invalid_host"
            else:
                return self.async_update_reload_and_abort(entry, data={CONF_HOSTS: hosts})

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(DATA_SCHEMA, user_input or entry.data),
            errors=errors,
        )
