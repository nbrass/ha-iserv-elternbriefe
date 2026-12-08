"""Coordinator: reads the letter overview and the pages of new letters."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, field
from datetime import datetime
import mimetypes
from pathlib import Path
import re
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    Attachment,
    InvalidAuth,
    IServClient,
    IServError,
    LetterDetail,
    LetterSummary,
    TwoFactorRequired,
)
from .const import (
    DETAIL_PAUSE_SECONDS,
    DOMAIN,
    EVENT_NEW_LETTER,
    LOGGER,
    MAX_EVENT_AGE,
    MEDIA_FOLDER,
    STORAGE_VERSION,
    UPDATE_INTERVAL,
)

type ElternbriefeConfigEntry = ConfigEntry[ElternbriefeCoordinator]


@dataclass(slots=True)
class Delivery:
    """A letter as delivered for one child (one row of the overview)."""

    letter_id: str
    child_id: str
    child: str
    title: str
    sender: str
    url: str
    unread: bool
    published: datetime | None
    sent: datetime | None = None
    deadline: datetime | None = None
    recipients: str = ""
    more_senders: str = ""
    text: str = ""
    response_requested: bool = False
    response_open: bool = False
    attachments: list[dict[str, Any]] = field(default_factory=list)

    @property
    def key(self) -> str:
        """Unique key of the delivery."""
        return f"{self.letter_id}/{self.child_id}"

    def to_store(self) -> dict[str, Any]:
        """Serialize for the store."""
        data = asdict(self)
        for name in ("published", "sent", "deadline"):
            value = data[name]
            data[name] = value.isoformat() if value else None
        return data

    @classmethod
    def from_store(cls, data: dict[str, Any]) -> Delivery:
        """Restore from the store."""
        values = dict(data)
        for name in ("published", "sent", "deadline"):
            values[name] = dt_util.parse_datetime(values[name]) if values.get(name) else None
        return cls(**values)


@dataclass(slots=True)
class ElternbriefeData:
    """Data handed to the entities."""

    deliveries: dict[str, Delivery]
    children: dict[str, str]

    def for_child(self, child_id: str) -> list[Delivery]:
        """Deliveries of one child, newest first."""
        return [d for d in self.deliveries.values() if d.child_id == child_id]


def _local(value: datetime | None) -> datetime | None:
    """Naive IServ local time → aware datetime in the time zone of Home Assistant."""
    if value is None:
        return None
    return value.replace(tzinfo=dt_util.get_default_time_zone())


def _safe_name(name: str) -> str:
    name = re.sub(r"[^\w.-]+", "_", name).strip("._")
    return name[:120] or "anhang"


class ElternbriefeCoordinator(DataUpdateCoordinator[ElternbriefeData]):
    """Polls the letter overview once an hour."""

    config_entry: ElternbriefeConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: ElternbriefeConfigEntry, client: IServClient
    ) -> None:
        """Set up the coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {client.host}",
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self._deliveries: dict[str, Delivery] = {}
        self._announced: set[str] = set()

    async def _async_setup(self) -> None:
        """Load remembered letters."""
        stored = await self._store.async_load() or {}
        self._announced = set(stored.get("announced", []))
        for data in stored.get("deliveries", {}).values():
            delivery = Delivery.from_store(data)
            self._deliveries[delivery.key] = delivery

    async def _async_update_data(self) -> ElternbriefeData:
        try:
            summaries = await self.client.async_get_letters()
        except (InvalidAuth, TwoFactorRequired) as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except IServError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        # Read a letter page once; open responses again each time (answered meanwhile?)
        to_fetch = {
            key
            for s in summaries
            if (old := self._deliveries.get(key := f"{s.letter_id}/{s.child_id}")) is None
            or old.response_open
        }
        pause = len(to_fetch) > 3
        deliveries: dict[str, Delivery] = {}
        for summary in summaries:
            key = f"{summary.letter_id}/{summary.child_id}"
            old = self._deliveries.get(key)
            delivery = self._from_summary(summary, old)
            if key in to_fetch:
                try:
                    detail = await self.client.async_get_letter(summary)
                except (InvalidAuth, TwoFactorRequired) as err:
                    raise ConfigEntryAuthFailed(
                        translation_domain=DOMAIN, translation_key="invalid_auth"
                    ) from err
                except IServError as err:
                    LOGGER.warning("Letter %s could not be read: %s", summary.letter_id, err)
                    if old is None:
                        continue  # try again with the next update
                else:
                    self._apply_detail(delivery, detail, old)
                if pause:
                    await asyncio.sleep(DETAIL_PAUSE_SECONDS)
            deliveries[key] = delivery

        await self._announce_new(deliveries)

        self._deliveries = deliveries
        self._announced &= {d.letter_id for d in deliveries.values()}
        await self._store.async_save(
            {
                "announced": sorted(self._announced),
                "deliveries": {k: d.to_store() for k, d in deliveries.items()},
            }
        )
        children = {d.child_id: d.child for d in deliveries.values()}
        return ElternbriefeData(deliveries=deliveries, children=children)

    @staticmethod
    def _from_summary(summary: LetterSummary, old: Delivery | None) -> Delivery:
        delivery = Delivery(
            letter_id=summary.letter_id,
            child_id=summary.child_id,
            child=summary.child,
            title=summary.title,
            sender=summary.sender,
            url=summary.url,
            unread=summary.unread,
            published=summary.published,
        )
        if old is not None:
            for name in (
                "sent",
                "deadline",
                "recipients",
                "more_senders",
                "text",
                "response_requested",
                "response_open",
                "attachments",
            ):
                setattr(delivery, name, getattr(old, name))
        return delivery

    @staticmethod
    def _apply_detail(delivery: Delivery, detail: LetterDetail, old: Delivery | None) -> None:
        delivery.title = detail.title or delivery.title
        delivery.sent = _local(detail.sent)
        delivery.deadline = _local(detail.deadline)
        delivery.recipients = detail.recipients
        delivery.more_senders = detail.more_senders
        delivery.text = detail.text
        delivery.response_requested = detail.response_requested
        delivery.response_open = detail.response_open
        known = {a["id"]: a for a in (old.attachments if old else [])}
        delivery.attachments = [
            known.get(a.attachment_id)
            or {"id": a.attachment_id, "name": a.name, "size": a.size, "url": a.url}
            for a in detail.attachments
        ]

    async def _announce_new(self, deliveries: dict[str, Delivery]) -> None:
        """Fire one event per letter that was not announced before."""
        by_letter: dict[str, list[Delivery]] = {}
        for delivery in deliveries.values():
            if delivery.letter_id not in self._announced:
                by_letter.setdefault(delivery.letter_id, []).append(delivery)
        oldest = dt_util.utcnow() - MAX_EVENT_AGE
        for letter_id, group in by_letter.items():
            first = group[0]
            self._announced.add(letter_id)
            if first.published is not None and first.published < oldest:
                continue  # old letter (first update, or shown again from the archive)
            await self._download_attachments(first)
            for other in group[1:]:
                other.attachments = first.attachments
            self.hass.bus.async_fire(EVENT_NEW_LETTER, self._event_data(group))

    def _event_data(self, group: list[Delivery]) -> dict[str, Any]:
        first = group[0]
        deadline = first.deadline
        return {
            "config_entry_id": self.config_entry.entry_id,
            "schule": self.client.host,
            "brief_id": first.letter_id,
            "titel": first.title,
            "text": first.text,
            "absender": first.sender,
            "weitere_absender": first.more_senders,
            "empfaenger": first.recipients,
            "versendet": (first.sent or first.published or dt_util.utcnow()).isoformat(),
            "rueckmeldungsfrist": deadline.isoformat() if deadline else None,
            "rueckmeldung_offen": any(d.response_open for d in group),
            "kinder": [d.child for d in group],
            "url": first.url,
            "anhaenge": [
                {
                    "name": a["name"],
                    "groesse": a.get("size", ""),
                    "media_content_id": a.get("media_content_id"),
                    "mime_type": a.get("mime_type"),
                }
                for a in first.attachments
            ],
        }

    async def _download_attachments(self, delivery: Delivery) -> None:
        """Store attachments in the local media folder (for ai_task)."""
        media = self.hass.config.media_dirs.get("local")
        if not media or not delivery.attachments:
            return
        folder = Path(media) / MEDIA_FOLDER / delivery.letter_id
        for item in delivery.attachments:
            if item.get("media_content_id"):
                continue
            attachment = Attachment(item["id"], item["name"], item.get("size", ""), item["url"])
            try:
                data, server_name, content_type = await self.client.async_get_attachment(attachment)
            except IServError as err:
                LOGGER.warning("Attachment of %s not loaded: %s", delivery.letter_id, err)
                continue
            name = _safe_name(attachment.name)
            if not Path(name).suffix:
                suffix = Path(server_name or "").suffix or (
                    mimetypes.guess_extension(content_type) or ""
                )
                name += suffix
            path = folder / name
            await self.hass.async_add_executor_job(_write_file, path, data)
            item["media_content_id"] = (
                f"media-source://media_source/local/{MEDIA_FOLDER}/{delivery.letter_id}/{name}"
            )
            item["mime_type"] = content_type


def _write_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
