"""Diagnostics: counts only, no letter content and no names."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from .coordinator import ElternbriefeConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ElternbriefeConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    deliveries = list(coordinator.data.deliveries.values())
    return {
        "host": coordinator.client.host,
        "children": len(coordinator.data.children),
        "deliveries": len(deliveries),
        "letters": len({d.letter_id for d in deliveries}),
        "unread": sum(d.unread for d in deliveries),
        "with_deadline": sum(d.deadline is not None for d in deliveries),
        "response_requested": sum(d.response_requested for d in deliveries),
        "response_open": sum(d.response_open for d in deliveries),
        "with_text": sum(bool(d.text) for d in deliveries),
        "attachments": sum(len(d.attachments) for d in deliveries),
        "attachments_downloaded": sum(
            1 for d in deliveries for a in d.attachments if a.get("media_content_id")
        ),
        "last_update_success": coordinator.last_update_success,
    }
