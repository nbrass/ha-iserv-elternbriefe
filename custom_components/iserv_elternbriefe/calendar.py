"""Calendar with the response deadlines (Rückmeldungsfristen) of all children."""

from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import Delivery, ElternbriefeConfigEntry, ElternbriefeCoordinator
from .entity import AccountEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ElternbriefeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the calendar."""
    async_add_entities([DeadlineCalendar(entry.runtime_data)])


class DeadlineCalendar(AccountEntity, CalendarEntity):
    """All-day event on the day of each response deadline."""

    def __init__(self, coordinator: ElternbriefeCoordinator) -> None:
        """Set up the calendar."""
        super().__init__(coordinator, "deadlines")

    def _events(self) -> list[CalendarEvent]:
        data = self.coordinator.data
        several = len(data.children) > 1
        events = []
        for delivery in data.deliveries.values():
            if delivery.deadline is not None:
                events.append(self._event(delivery, several))
        return sorted(events, key=lambda e: e.start)

    @staticmethod
    def _event(delivery: Delivery, several: bool) -> CalendarEvent:
        deadline = dt_util.as_local(delivery.deadline)  # type: ignore[arg-type]
        summary = f"Rückmeldung: {delivery.title}"
        if several:
            summary += f" ({delivery.child.split()[0] if delivery.child else ''})"
        state = "offen" if delivery.response_open else "erledigt"
        if not delivery.response_requested:
            state = "keine Antwort vorgesehen"
        return CalendarEvent(
            start=deadline.date(),
            end=deadline.date() + timedelta(days=1),
            summary=summary,
            description=(
                f"Frist: {deadline:%d.%m.%Y %H:%M} Uhr ({state})\n"
                f"Kind: {delivery.child}\n{delivery.url}"
            ),
            uid=delivery.key,
        )

    @property
    def event(self) -> CalendarEvent | None:
        """Next deadline that has not passed."""
        today = dt_util.now().date()
        return next((e for e in self._events() if e.end > today), None)  # type: ignore[operator]

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Deadlines between start and end."""
        start = dt_util.as_local(start_date).date()
        end = dt_util.as_local(end_date).date()
        return [e for e in self._events() if e.end > start and e.start <= end]  # type: ignore[operator]
