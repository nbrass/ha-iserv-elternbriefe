"""Sensors: newest letter (account), unread / open responses / next deadline (child)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import RECENT_LETTERS
from .coordinator import Delivery, ElternbriefeConfigEntry, ElternbriefeCoordinator
from .entity import AccountEntity, ChildEntity

PARALLEL_UPDATES = 0


def _newest_first(deliveries: list[Delivery]) -> list[Delivery]:
    epoch = dt_util.utc_from_timestamp(0)
    return sorted(deliveries, key=lambda d: d.published or epoch, reverse=True)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ElternbriefeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors; children that appear later get their sensors then."""
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def add_children() -> None:
        new = [c for c in coordinator.data.children if c not in known]
        if not new:
            return
        known.update(new)
        async_add_entities(
            entity
            for child_id in new
            for entity in (
                UnreadSensor(coordinator, child_id),
                OpenResponsesSensor(coordinator, child_id),
                NextDeadlineSensor(coordinator, child_id),
            )
        )

    async_add_entities([NewestLetterSensor(coordinator)])
    add_children()
    entry.async_on_unload(coordinator.async_add_listener(add_children))


class NewestLetterSensor(AccountEntity, SensorEntity):
    """Title of the newest letter; the last letters as attribute."""

    _unrecorded_attributes = frozenset({"briefe"})

    def __init__(self, coordinator: ElternbriefeCoordinator) -> None:
        """Set up the sensor."""
        super().__init__(coordinator, "newest_letter")

    def _letters(self) -> list[Delivery]:
        seen: set[str] = set()
        letters = []
        for delivery in _newest_first(list(self.coordinator.data.deliveries.values())):
            if delivery.letter_id not in seen:
                seen.add(delivery.letter_id)
                letters.append(delivery)
        return letters

    @property
    def native_value(self) -> str | None:
        """Title of the newest letter."""
        letters = self._letters()
        return letters[0].title[:255] if letters else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Newest letter and the last letters."""
        letters = self._letters()
        data = self.coordinator.data.deliveries.values()
        recent = []
        for letter in letters[:RECENT_LETTERS]:
            group = [d for d in data if d.letter_id == letter.letter_id]
            recent.append(
                {
                    "titel": letter.title,
                    "veroeffentlicht": letter.published.isoformat() if letter.published else None,
                    "kinder": [d.child for d in group],
                    "ungelesen": any(d.unread for d in group),
                    "rueckmeldungsfrist": letter.deadline.isoformat() if letter.deadline else None,
                    "rueckmeldung_offen": any(d.response_open for d in group),
                    "url": letter.url,
                }
            )
        newest = recent[0] if recent else {}
        return {
            "veroeffentlicht": newest.get("veroeffentlicht"),
            "url": newest.get("url"),
            "briefe": recent,
        }


class UnreadSensor(ChildEntity, SensorEntity):
    """Number of letters IServ marks as unread for a child."""

    def __init__(self, coordinator: ElternbriefeCoordinator, child_id: str) -> None:
        """Set up the sensor."""
        super().__init__(coordinator, child_id, "unread_letters")

    @property
    def native_value(self) -> int:
        """Number of unread letters."""
        return sum(d.unread for d in self.coordinator.data.for_child(self.child_id))


class OpenResponsesSensor(ChildEntity, SensorEntity):
    """Number of letters waiting for a response (confirmation) for a child."""

    _unrecorded_attributes = frozenset({"briefe"})

    def __init__(self, coordinator: ElternbriefeCoordinator, child_id: str) -> None:
        """Set up the sensor."""
        super().__init__(coordinator, child_id, "open_responses")

    def _open(self) -> list[Delivery]:
        far = dt_util.utc_from_timestamp(2**33)
        return sorted(
            (d for d in self.coordinator.data.for_child(self.child_id) if d.response_open),
            key=lambda d: d.deadline or far,
        )

    @property
    def native_value(self) -> int:
        """Number of open responses."""
        return len(self._open())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The open letters, earliest deadline first."""
        return {
            "briefe": [
                {
                    "titel": d.title,
                    "rueckmeldungsfrist": d.deadline.isoformat() if d.deadline else None,
                    "url": d.url,
                }
                for d in self._open()
            ]
        }


class NextDeadlineSensor(ChildEntity, SensorEntity):
    """Next deadline of an open response for a child."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator: ElternbriefeCoordinator, child_id: str) -> None:
        """Set up the sensor."""
        super().__init__(coordinator, child_id, "next_deadline")

    def _next(self) -> Delivery | None:
        now = dt_util.now()
        upcoming = [
            d
            for d in self.coordinator.data.for_child(self.child_id)
            if d.response_open and d.deadline and d.deadline >= now
        ]
        return min(upcoming, key=lambda d: d.deadline, default=None)  # type: ignore[arg-type,return-value]

    @property
    def native_value(self) -> datetime | None:
        """Deadline."""
        delivery = self._next()
        return delivery.deadline if delivery else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Letter of the deadline."""
        delivery = self._next()
        return {
            "titel": delivery.title if delivery else None,
            "url": delivery.url if delivery else None,
        }
