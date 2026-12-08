"""Base entities: one device per account, one device per child."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import ElternbriefeCoordinator


def account_device(coordinator: ElternbriefeCoordinator) -> DeviceInfo:
    """Device of the IServ account (school)."""
    return DeviceInfo(
        identifiers={(DOMAIN, coordinator.config_entry.entry_id)},
        name=f"Elternbriefe {coordinator.client.host}",
        manufacturer="IServ",
        model="Elternbriefe",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url=f"{coordinator.client.base_url}/iserv/parentletter/",
    )


class AccountEntity(CoordinatorEntity[ElternbriefeCoordinator]):
    """Entity of the account device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: ElternbriefeCoordinator, key: str) -> None:
        """Set up the entity."""
        super().__init__(coordinator)
        self._attr_translation_key = key
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{key}"
        self._attr_device_info = account_device(coordinator)


class ChildEntity(CoordinatorEntity[ElternbriefeCoordinator]):
    """Entity of one child."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: ElternbriefeCoordinator, child_id: str, key: str) -> None:
        """Set up the entity."""
        super().__init__(coordinator)
        entry_id = coordinator.config_entry.entry_id
        self.child_id = child_id
        name = coordinator.data.children.get(child_id, child_id)
        first_name = name.split()[0] if name.split() else name
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry_id}_{child_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry_id}_{child_id}")},
            name=f"Elternbriefe {first_name}",
            manufacturer="IServ",
            model="Elternbriefe",
            entry_type=DeviceEntryType.SERVICE,
            via_device=(DOMAIN, entry_id),
        )
