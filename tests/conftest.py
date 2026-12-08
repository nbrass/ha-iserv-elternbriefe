"""Shared fixtures."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.iserv_elternbriefe.api import (
    LetterSummary,
    parse_index,
    parse_letter,
)
from custom_components.iserv_elternbriefe.const import DOMAIN

FIXTURES = Path(__file__).parent / "fixtures"
BASE_URL = "https://schule.example"
LETTER_A = "aaaa1111-0000-4000-8000-000000000001"


def page(name: str) -> str:
    """Return a fixture page."""
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations in all tests."""
    return


@pytest.fixture(autouse=True)
def media_dir(hass, tmp_path) -> Path:
    """Local media folder in a temporary directory."""
    hass.config.media_dirs = {"local": str(tmp_path / "media")}
    return tmp_path / "media"


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Config entry of a parent account."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="schule.example (eltern)",
        unique_id="schule.example:eltern",
        data={CONF_URL: BASE_URL, CONF_USERNAME: "eltern", CONF_PASSWORD: "geheim"},
    )


def letter_page(summary: LetterSummary) -> str:
    """Letter A asks for a response, letter B is plain."""
    return page("letter_response.html" if summary.letter_id == LETTER_A else "letter_plain.html")


@pytest.fixture
def mock_client() -> Generator[MagicMock]:
    """IServ client with the fixture pages."""
    client = MagicMock()
    client.host = "schule.example"
    client.base_url = BASE_URL
    client.async_get_letters = AsyncMock(
        side_effect=lambda: parse_index(page("index.html"), BASE_URL)
    )
    client.async_get_letter = AsyncMock(
        side_effect=lambda summary: parse_letter(letter_page(summary), BASE_URL)
    )
    client.async_get_attachment = AsyncMock(
        return_value=(b"%PDF-1.4", "Wandertag 2026.pdf", "application/pdf")
    )
    with patch("custom_components.iserv_elternbriefe.IServClient", return_value=client):
        yield client
