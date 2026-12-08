"""Tests of setup, updates, events, sensors, calendar and diagnostics."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)

from custom_components.iserv_elternbriefe.api import (
    CannotConnect,
    InvalidAuth,
    LetterSummary,
    parse_index,
    parse_letter,
)
from custom_components.iserv_elternbriefe.const import DOMAIN, EVENT_NEW_LETTER

from .conftest import BASE_URL, LETTER_A, page

NOW = "2026-12-08 11:00:00+00:00"
CHILD_1 = "cccc0000-0000-4000-8000-000000000001"
CHILD_2 = "cccc0000-0000-4000-8000-000000000002"


@pytest.fixture(autouse=True)
def frozen_time(freezer: FrozenDateTimeFactory) -> FrozenDateTimeFactory:
    freezer.move_to(NOW)
    return freezer


async def setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def entity_id(hass: HomeAssistant, unique_id: str, domain: str = "sensor") -> str:
    found = er.async_get(hass).async_get_entity_id(domain, DOMAIN, unique_id)
    assert found
    return found


async def test_setup_and_first_events(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry, media_dir: Path
) -> None:
    events = async_capture_events(hass, EVENT_NEW_LETTER)
    await setup(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    # Only letter A is recent; it went to two children but fires once
    assert len(events) == 1
    data = events[0].data
    assert data["brief_id"] == LETTER_A
    assert data["kinder"] == ["Anna Beispiel", "Ben Beispiel"]
    assert data["rueckmeldungsfrist"] == "2026-12-16T20:00:00-08:00"
    assert data["versendet"] == "2026-12-02T11:00:00-08:00"
    assert data["rueckmeldung_offen"] is True
    assert data["schule"] == "schule.example"
    assert "Baldeneysee" in data["text"]
    first, second = data["anhaenge"]
    assert first["media_content_id"] == (
        f"media-source://media_source/local/iserv_elternbriefe/{LETTER_A}/Wandertag_2026.pdf"
    )
    assert first["mime_type"] == "application/pdf"
    assert second["media_content_id"].endswith("/696F247C-4A59.pdf")
    assert (media_dir / "iserv_elternbriefe" / LETTER_A / "Wandertag_2026.pdf").read_bytes() == (
        b"%PDF-1.4"
    )
    # one letter page per child and letter
    assert mock_client.async_get_letter.await_count == 3


async def test_entities(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    await setup(hass, mock_config_entry)
    entry_id = mock_config_entry.entry_id

    newest = hass.states.get(entity_id(hass, f"{entry_id}_newest_letter"))
    assert newest.state == "Wandertag Klasse 5"
    assert [b["titel"] for b in newest.attributes["briefe"]] == [
        "Wandertag Klasse 5",
        "Elternabend",
    ]
    assert newest.attributes["briefe"][0]["kinder"] == ["Anna Beispiel", "Ben Beispiel"]
    assert newest.attributes["briefe"][0]["ungelesen"] is True

    unread_1 = hass.states.get(entity_id(hass, f"{entry_id}_{CHILD_1}_unread_letters"))
    unread_2 = hass.states.get(entity_id(hass, f"{entry_id}_{CHILD_2}_unread_letters"))
    assert (unread_1.state, unread_2.state) == ("1", "0")

    open_1 = hass.states.get(entity_id(hass, f"{entry_id}_{CHILD_1}_open_responses"))
    assert open_1.state == "1"
    assert open_1.attributes["briefe"][0]["titel"] == "Wandertag Klasse 5"

    deadline = hass.states.get(entity_id(hass, f"{entry_id}_{CHILD_1}_next_deadline"))
    assert deadline.state == "2026-12-17T04:00:00+00:00"
    assert deadline.attributes["titel"] == "Wandertag Klasse 5"

    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry_id)
    assert sorted(d.name for d in devices) == [
        "Elternbriefe Anna",
        "Elternbriefe Ben",
        "Elternbriefe schule.example",
    ]


async def test_calendar(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    await setup(hass, mock_config_entry)
    calendar = entity_id(hass, f"{mock_config_entry.entry_id}_deadlines", "calendar")
    state = hass.states.get(calendar)
    assert state.attributes["message"] == "Rückmeldung: Wandertag Klasse 5 (Anna)"
    assert state.attributes["start_time"] == "2026-12-16 00:00:00"

    result = await hass.services.async_call(
        "calendar",
        "get_events",
        {"entity_id": calendar, "start_date_time": "2026-12-01 00:00", "duration": {"days": 30}},
        blocking=True,
        return_response=True,
    )
    events = result[calendar]["events"]
    assert len(events) == 2
    assert "Frist: 16.12.2026 20:00 Uhr (offen)" in events[0]["description"]

    result = await hass.services.async_call(
        "calendar",
        "get_events",
        {"entity_id": calendar, "start_date_time": "2027-01-01 00:00", "duration": {"days": 1}},
        blocking=True,
        return_response=True,
    )
    assert result[calendar]["events"] == []


async def test_updates(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    frozen_time: FrozenDateTimeFactory,
) -> None:
    events = async_capture_events(hass, EVENT_NEW_LETTER)
    await setup(hass, mock_config_entry)
    assert len(events) == 1
    mock_client.async_get_letter.reset_mock()

    # Letter A was answered for both children; only open letters are read again
    def answered(summary: LetterSummary):
        name = "letter_answered.html" if summary.letter_id == LETTER_A else "letter_plain.html"
        return parse_letter(page(name), BASE_URL)

    mock_client.async_get_letter.side_effect = answered
    frozen_time.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_client.async_get_letter.await_count == 2
    assert len(events) == 1
    open_1 = entity_id(hass, f"{mock_config_entry.entry_id}_{CHILD_1}_open_responses")
    assert hass.states.get(open_1).state == "0"
    deadline = entity_id(hass, f"{mock_config_entry.entry_id}_{CHILD_1}_next_deadline")
    assert hass.states.get(deadline).state == "unknown"

    # A new letter appears for a third child
    html = (
        page("index.html")
        .replace(CHILD_2, "cccc0000-0000-4000-8000-000000000003")
        .replace(
            "aaaa1111-0000-4000-8000-000000000001/cccc0000-0000-4000-8000-000000000003",
            "eeee5555-0000-4000-8000-000000000005/cccc0000-0000-4000-8000-000000000003",
        )
        .replace("Ben Beispiel", "Clara Beispiel")
    )
    mock_client.async_get_letters.side_effect = lambda: parse_index(html, BASE_URL)
    frozen_time.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(events) == 2
    assert events[1].data["brief_id"] == "eeee5555-0000-4000-8000-000000000005"
    assert events[1].data["kinder"] == ["Clara Beispiel"]
    assert hass.states.get(
        entity_id(
            hass,
            f"{mock_config_entry.entry_id}_cccc0000-0000-4000-8000-000000000003_unread_letters",
        )
    )


async def test_restart_does_not_repeat_events(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    events = async_capture_events(hass, EVENT_NEW_LETTER)
    await setup(hass, mock_config_entry)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert len(events) == 1
    # Plain letter is known from the store, only the open letter is read again
    assert mock_client.async_get_letter.await_count == 5


async def test_letter_page_error_is_retried(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    frozen_time: FrozenDateTimeFactory,
) -> None:
    events = async_capture_events(hass, EVENT_NEW_LETTER)
    mock_client.async_get_letter.side_effect = CannotConnect("weg")
    await setup(hass, mock_config_entry)
    assert events == []
    assert mock_config_entry.state is ConfigEntryState.LOADED

    mock_client.async_get_letter.side_effect = lambda s: parse_letter(
        page("letter_response.html" if s.letter_id == LETTER_A else "letter_plain.html"), BASE_URL
    )
    frozen_time.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(events) == 1


async def test_open_letter_error_keeps_old_data(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    frozen_time: FrozenDateTimeFactory,
) -> None:
    await setup(hass, mock_config_entry)
    mock_client.async_get_letter.side_effect = CannotConnect("weg")
    frozen_time.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    open_1 = entity_id(hass, f"{mock_config_entry.entry_id}_{CHILD_1}_open_responses")
    assert hass.states.get(open_1).state == "1"


@pytest.mark.parametrize(
    ("error", "state"),
    [(InvalidAuth, ConfigEntryState.SETUP_ERROR), (CannotConnect, ConfigEntryState.SETUP_RETRY)],
)
async def test_setup_errors(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    error: type[Exception],
    state: ConfigEntryState,
) -> None:
    mock_client.async_get_letters.side_effect = error
    await setup(hass, mock_config_entry)
    assert mock_config_entry.state is state
    if error is InvalidAuth:
        flows = hass.config_entries.flow.async_progress()
        assert flows[0]["context"]["source"] == "reauth"


async def test_auth_error_on_letter_page(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    mock_client.async_get_letter.side_effect = InvalidAuth
    await setup(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_no_media_folder(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    hass.config.media_dirs = {}
    events = async_capture_events(hass, EVENT_NEW_LETTER)
    await setup(hass, mock_config_entry)
    assert events[0].data["anhaenge"][0]["media_content_id"] is None
    mock_client.async_get_attachment.assert_not_called()


async def test_attachment_error(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    mock_client.async_get_attachment.side_effect = CannotConnect("weg")
    events = async_capture_events(hass, EVENT_NEW_LETTER)
    await setup(hass, mock_config_entry)
    assert [a["media_content_id"] for a in events[0].data["anhaenge"]] == [None, None]


async def test_unload_and_remove(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    await setup(hass, mock_config_entry)
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    await setup(hass, mock_config_entry)
    result = await get_diagnostics_for_config_entry(hass, hass_client, mock_config_entry)
    assert result == {
        "host": "schule.example",
        "children": 2,
        "deliveries": 3,
        "letters": 2,
        "unread": 1,
        "with_deadline": 2,
        "response_requested": 2,
        "response_open": 2,
        "with_text": 3,
        "attachments": 4,
        "attachments_downloaded": 4,
        "last_update_success": True,
    }
