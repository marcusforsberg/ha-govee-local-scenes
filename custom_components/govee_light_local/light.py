"""Govee light local."""

import logging
from time import monotonic
from typing import Any, override

from govee_local_api import GoveeDevice, GoveeLightFeatures

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_EFFECT,
    ATTR_RGB_COLOR,
    ColorMode,
    LightEntity,
    LightEntityFeature,
    filter_supported_color_modes,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoredExtraData, RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DEVICE_TIMEOUT, DOMAIN, MANUFACTURER
from .coordinator import GoveeLocalApiCoordinator, GoveeLocalConfigEntry
from .mode_report import ModeReport
from .scene_color import scene_color
from .scene_library import SceneLibrary, match_effect, send_scene

_LOGGER = logging.getLogger(__name__)

_NONE_SCENE = "none"
# A report that was on its way during a command still describes the mode before it
_REPORT_GRACE = 3.0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: GoveeLocalConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Govee light setup."""

    coordinator = config_entry.runtime_data
    library = SceneLibrary(hass)

    async def build(device: GoveeDevice) -> GoveeLight:
        return GoveeLight(coordinator, device, await library.async_effects(device.sku))

    async def add(device: GoveeDevice) -> None:
        async_add_entities([await build(device)])

    def discovery_callback(device: GoveeDevice, is_new: bool) -> bool:
        if is_new:
            hass.async_create_task(add(device))
        return True

    async_add_entities([await build(device) for device in coordinator.devices])

    await coordinator.set_discovery_callback(discovery_callback)


class GoveeLight(CoordinatorEntity[GoveeLocalApiCoordinator], RestoreEntity, LightEntity):
    """Govee Light."""

    _attr_translation_key = "govee_light"
    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_color_modes: set[ColorMode] | None = None
    _fixed_color_mode: ColorMode | None = None
    _attr_effect_list: list[str] | None = None
    _attr_effect: str | None = None
    _effect_color: tuple[int, int, int] | None = None
    # What the light reported when the effect started. It keeps reporting that
    # during an effect, so another value means that the effect has ended.
    _effect_base: tuple[ColorMode, tuple[int, int, int] | int] | None = None
    # Whether the light itself has reported the current effect
    _effect_reported = False
    _last_command = float("-inf")
    _attr_supported_features: LightEntityFeature = LightEntityFeature(0)
    _last_color_state: (
        tuple[
            ColorMode,
            int | None,
            tuple[int, int, int] | int | None,
        ]
        | None
    ) = None

    def __init__(
        self,
        coordinator: GoveeLocalApiCoordinator,
        device: GoveeDevice,
        effects: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        """Govee Light constructor."""

        super().__init__(coordinator)
        self._device = device

        self._attr_unique_id = device.fingerprint

        capabilities = device.capabilities
        color_modes = {ColorMode.ONOFF}
        if capabilities:
            if GoveeLightFeatures.COLOR_RGB & capabilities.features:
                color_modes.add(ColorMode.RGB)
            if GoveeLightFeatures.COLOR_KELVIN_TEMPERATURE & capabilities.features:
                color_modes.add(ColorMode.COLOR_TEMP)
                self._attr_max_color_temp_kelvin = 9000
                self._attr_min_color_temp_kelvin = 2000
            if GoveeLightFeatures.BRIGHTNESS & capabilities.features:
                color_modes.add(ColorMode.BRIGHTNESS)

            if GoveeLightFeatures.SCENES & capabilities.features and capabilities.scenes:
                self._attr_supported_features = LightEntityFeature.EFFECT
                self._attr_effect_list = [_NONE_SCENE, *capabilities.scenes.keys()]

        self._local_effects = effects or {}
        self._effect_by_code = {
            scene["code"]: name for name, scene in reversed(self._local_effects.items())
        }
        if self._local_effects:
            self._attr_supported_features = LightEntityFeature.EFFECT
            self._attr_effect_list = [_NONE_SCENE, *self._local_effects]

        supported_color_modes = filter_supported_color_modes(color_modes)
        self._attr_supported_color_modes = supported_color_modes
        if len(supported_color_modes) == 1:
            # If the light supports only a single color mode, set it now
            self._fixed_color_mode = next(iter(supported_color_modes))

        self._attr_device_info = DeviceInfo(
            identifiers={
                # Serial numbers are unique identifiers within a specific domain
                (DOMAIN, device.fingerprint)
            },
            name=device.sku,
            manufacturer=MANUFACTURER,
            model_id=device.sku,
            serial_number=device.fingerprint,
        )

    @property
    @override
    def available(self) -> bool:
        """Return if the device is reachable.

        The underlying library updates ``lastseen`` whenever the device
        replies to a status request. The coordinator polls every
        ``SCAN_INTERVAL``, so if we have not heard back within
        ``DEVICE_TIMEOUT`` we consider the device offline.
        """
        if not super().available:
            return False
        return dt_util.utcnow() - self._device.lastseen < DEVICE_TIMEOUT

    @property
    @override
    def is_on(self) -> bool:
        """Return true if device is on (brightness above 0)."""
        return self._device.on

    @property
    @override
    def brightness(self) -> int:
        """Return the brightness of this light between 0..255."""
        return int((self._device.brightness / 100.0) * 255.0)

    @property
    @override
    def color_temp_kelvin(self) -> int | None:
        """Return the color temperature in Kelvin."""
        return self._device.temperature_color

    @property
    @override
    def rgb_color(self) -> tuple[int, int, int] | None:
        """Return the rgb color, during an effect the color of the effect."""
        if self._showing_effect:
            return self._effect_color
        return self._device.rgb_color

    @property
    @override
    def color_mode(self) -> ColorMode:
        """Return the color mode."""
        if self._fixed_color_mode:
            # The light supports only a single color mode, return it
            return self._fixed_color_mode

        if self._showing_effect:
            # Without a color that describes the effect, report none
            return ColorMode.RGB if self._effect_color else ColorMode.BRIGHTNESS

        return self._device_color_mode

    @property
    def _device_color_mode(self) -> ColorMode:
        """Return the color mode that the light reports.

        The light supports both color temperature and RGB, determine which
        mode the light is in.
        """
        if self._device.temperature_color is not None and self._device.temperature_color > 0:
            return ColorMode.COLOR_TEMP
        return ColorMode.RGB

    @property
    def _device_color(self) -> tuple[ColorMode, tuple[int, int, int] | int] | None:
        """Return the color that the light reports, None before its first report."""
        if self._device_color_mode == ColorMode.COLOR_TEMP:
            return ColorMode.COLOR_TEMP, self._device.temperature_color
        red, green, blue = self._device.rgb_color
        if not (red or green or blue):
            return None
        return ColorMode.RGB, (red, green, blue)

    @property
    def _showing_effect(self) -> bool:
        """Return true if the color of the light is that of the effect."""
        if self._attr_effect is None:
            return False
        color = self._device_color
        return color is None or self._effect_base is None or color == self._effect_base

    def _set_effect(self, effect: str) -> None:
        self._attr_effect = effect
        self._effect_reported = False
        self._effect_color = None
        if ColorMode.RGB in (self._attr_supported_color_modes or ()):
            self._effect_color = scene_color(self._device.sku, self._local_effects.get(effect, {}))
        self._effect_base = self._device_color

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the device on."""

        self._last_command = monotonic()
        requested = kwargs.get(ATTR_EFFECT)
        effect = match_effect(requested, self._attr_effect_list)
        if requested and effect is None:
            _LOGGER.warning("Unknown effect %r for %s", requested, self.entity_id)
        if effect and effect != _NONE_SCENE:
            self._save_last_color_state()
            self._set_effect(effect)
            if effect in self._local_effects:
                scene = self._local_effects[effect]
                transport = self._device.transport
                if transport is not None and not transport.is_closing():
                    send_scene(self._device.ip, scene, transport)
                else:
                    await self.hass.async_add_executor_job(send_scene, self._device.ip, scene)
            else:
                _LOGGER.debug("Sending built-in scene %s to %s", effect, self._device.ip)
                await self.coordinator.set_scene(self._device, effect)
        elif ATTR_RGB_COLOR in kwargs:
            self._attr_color_mode = ColorMode.RGB
            self._attr_effect = None
            self._last_color_state = None
            red, green, blue = kwargs[ATTR_RGB_COLOR]
            await self.coordinator.set_rgb_color(self._device, red, green, blue)
        elif ATTR_COLOR_TEMP_KELVIN in kwargs:
            self._attr_color_mode = ColorMode.COLOR_TEMP
            self._attr_effect = None
            self._last_color_state = None
            temperature: float = kwargs[ATTR_COLOR_TEMP_KELVIN]
            await self.coordinator.set_temperature(self._device, int(temperature))
        elif effect == _NONE_SCENE:
            self._attr_effect = None
            await self._restore_last_color_state()

        if ATTR_BRIGHTNESS in kwargs:
            brightness: int = int((float(kwargs[ATTR_BRIGHTNESS]) / 255.0) * 100.0)
            await self.coordinator.set_brightness(self._device, brightness)

        if not self.is_on or not kwargs:
            await self.coordinator.turn_on(self._device)

        self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the device off."""
        await self.coordinator.turn_off(self._device)
        self.async_write_ha_state()

    @override
    async def async_added_to_hass(self) -> None:
        """Register update callback when entity is added."""
        await super().async_added_to_hass()
        await self._async_restore_effect()
        self._device.set_update_callback(self._update_callback)
        self.coordinator.set_mode_callback(self._device, self._mode_callback)

    async def _async_restore_effect(self) -> None:
        """Restore the effect, the light does not report which one it plays."""
        extra_data = await self.async_get_last_extra_data()
        if extra_data is None or self._attr_effect is not None:
            return
        stored = extra_data.as_dict()
        effect = match_effect(stored.get("effect"), self._attr_effect_list)
        if effect is None:
            return
        self._set_effect(effect)
        if temperature := stored.get("color_temp_kelvin"):
            self._effect_base = (ColorMode.COLOR_TEMP, temperature)
        elif rgb := stored.get("rgb_color"):
            self._effect_base = (ColorMode.RGB, (rgb[0], rgb[1], rgb[2]))
        if self._effect_base:
            color_mode, color = self._effect_base
            self._last_color_state = (color_mode, None, color)

    @property
    @override
    def extra_restore_state_data(self) -> RestoredExtraData:
        """Return the effect and the color that the light reports during it."""
        color_mode, color = self._effect_base or (None, None)
        return RestoredExtraData(
            {
                "effect": self._attr_effect if self._showing_effect else None,
                "color_temp_kelvin": color if color_mode == ColorMode.COLOR_TEMP else None,
                "rgb_color": color if color_mode == ColorMode.RGB else None,
            }
        )

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Unregister update callback when entity is removed."""
        self._device.set_update_callback(None)
        self.coordinator.set_mode_callback(self._device, None)
        await super().async_will_remove_from_hass()

    @callback
    def _update_callback(self, device: GoveeDevice) -> None:
        """Handle device state updates pushed by the library."""
        if self._attr_effect is not None and self._effect_base is None:
            self._effect_base = self._device_color
        self.async_write_ha_state()

    @callback
    def _mode_callback(self, report: ModeReport) -> None:
        """Follow scenes that were started or ended outside Home Assistant."""
        if monotonic() - self._last_command < _REPORT_GRACE:
            return
        effect = self._effect_by_code.get(report.scene_code)
        if effect == self._attr_effect:
            self._effect_reported = effect is not None
            return
        if effect is not None:
            self._save_last_color_state()
            self._set_effect(effect)
            self._effect_reported = True
        elif self._effect_reported:
            # Only trust the end of an effect that the light has reported before
            self._attr_effect = None
            self._effect_reported = False
            self._last_color_state = None
        else:
            return
        self.async_write_ha_state()

    def _save_last_color_state(self) -> None:
        color_mode = self._device_color_mode
        color: tuple[int, int, int] | int | None = (
            self._device.temperature_color
            if color_mode == ColorMode.COLOR_TEMP
            else self._device.rgb_color
        )
        self._last_color_state = (color_mode, self.brightness, color)

    async def _restore_last_color_state(self) -> None:
        if self._last_color_state:
            color_mode, brightness, color = self._last_color_state
            if color_mode == ColorMode.RGB and isinstance(color, tuple):
                await self.coordinator.set_rgb_color(self._device, *color)
            elif color_mode == ColorMode.COLOR_TEMP and isinstance(color, int):
                await self.coordinator.set_temperature(self._device, color)
            if brightness:
                await self.coordinator.set_brightness(
                    self._device, int((float(brightness) / 255.0) * 100.0)
                )
            self._last_color_state = None
