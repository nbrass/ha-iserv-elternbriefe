"""Read-only client for the parent letters (Elternbriefe) module of an IServ server.

IServ has no public API for parents. This client signs in like a browser and reads
the server-rendered HTML pages of the module. It only ever sends GET requests after
the sign-in: it never answers a letter, confirms it, or hides it.

The module has no Home Assistant imports so it can later move into its own library.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
import logging
import re
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

import aiohttp
from bs4 import BeautifulSoup, Tag

_LOGGER = logging.getLogger(__name__)

INDEX_PATH = "/iserv/parentletter/parent/index"
HOME_PATH = "/iserv/"
SESSION_COOKIE = "IServSession"
LOGIN_FAILED_MARKER = "Anmeldung fehlgeschlagen"
MAX_CLIENT_REDIRECTS = 6
TIMEOUT = aiohttp.ClientTimeout(total=30)
MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024

SHOW_LINK_RE = re.compile(r"/iserv/parentletter/parent/show/([0-9a-fA-F-]+)/([0-9a-fA-F-]+)")
ATTACHMENT_RE = re.compile(r"/iserv/parentletter/attachment/([0-9a-fA-F-]+)")
META_REFRESH_RE = re.compile(r"url=([^;]+)", re.IGNORECASE)
JS_REDIRECT_RE = re.compile(
    r"""(?:window\.location(?:\.href)?|location\.href|location\.replace)"""
    r"""\s*=?\s*\(?\s*['"]([^'"]+)['"]"""
)
DATE_TIME_RE = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})(?:\s+(\d{1,2}):(\d{2}))?")

# Labels of the header table on a letter page
LABEL_CHILD = "Kind"
LABEL_RECIPIENTS = "Empfänger"
LABEL_SENDER = "Absender"
LABEL_MORE_SENDERS = "Weitere Absender"
LABEL_DEADLINE = "Rückmeldungsfrist"
LABEL_SENT = "Versandzeitpunkt"


class IServError(Exception):
    """Base error of this client."""


class CannotConnect(IServError):
    """The server could not be reached or answered with a server error."""


class InvalidAuth(IServError):
    """The server refused the user name or password."""


class TwoFactorRequired(IServError):
    """The account uses two-factor authentication, which is not supported."""


class UnexpectedPage(IServError):
    """A page did not look as expected (layout changed or module missing)."""


@dataclass(frozen=True, slots=True)
class LetterSummary:
    """One row of the letter overview."""

    letter_id: str
    child_id: str
    title: str
    child: str
    sender: str
    published: datetime | None
    unread: bool
    url: str


@dataclass(frozen=True, slots=True)
class Attachment:
    """Attachment link of a letter."""

    attachment_id: str
    name: str
    size: str
    url: str


@dataclass(frozen=True, slots=True)
class LetterDetail:
    """Content of one letter page.

    `sent` and `deadline` are naive local times as shown by IServ.
    """

    title: str
    child: str
    recipients: str
    sender: str
    more_senders: str
    sent: datetime | None
    deadline: datetime | None
    text: str
    attachments: list[Attachment] = field(default_factory=list)
    response_requested: bool = False
    response_open: bool = False


def normalize_url(url: str) -> str:
    """Return the base URL (scheme and host) of an IServ server."""
    url = url.strip()
    if "://" not in url:
        url = f"https://{url}"
    parts = urlsplit(url)
    if not parts.netloc:
        raise ValueError("no host in URL")
    return f"{parts.scheme}://{parts.netloc}"


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def parse_date_time(text: str) -> datetime | None:
    """Parse `16.12.2026 20:00` (or a date only) into a naive datetime."""
    match = DATE_TIME_RE.search(text or "")
    if not match:
        return None
    day, month, year, hour, minute = match.groups()
    try:
        return datetime(int(year), int(month), int(day), int(hour or 0), int(minute or 0))
    except ValueError:
        return None


def has_login_form(html: str) -> bool:
    """Return True if the page contains a password field (session expired)."""
    soup = BeautifulSoup(html, "html.parser")
    return soup.find("input", attrs={"type": "password"}) is not None


def find_login_form(html: str, page_url: str) -> tuple[str, dict[str, str]] | None:
    """Return action URL and prefilled fields of the form with a password field."""
    soup = BeautifulSoup(html, "html.parser")
    for form in soup.find_all("form"):
        if form.find("input", attrs={"type": "password"}) is None:
            continue
        fields: dict[str, str] = {}
        for control in form.find_all(["input", "select", "textarea"]):
            name = control.get("name")
            kind = (control.get("type") or "").lower()
            if not name or kind in ("submit", "button", "image"):
                continue
            if kind in ("checkbox", "radio") and not control.has_attr("checked"):
                if name == "_remember_me":
                    fields[name] = ""  # set to "on" by the sign-in (longer session)
                continue
            fields[name] = control.get("value") or ""
        action = urljoin(page_url, form.get("action") or page_url)
        return action, fields
    return None


def is_two_factor_page(html: str) -> bool:
    """Return True if IServ asks for a second factor."""
    soup = BeautifulSoup(html, "html.parser")
    for control in soup.find_all("input"):
        name = control.get("name") or ""
        if name == "otp" or name.startswith("two_factor_login_form["):
            return True
    return False


def find_client_redirect(html: str, page_url: str) -> str | None:
    """Return the target of a meta refresh or JavaScript redirect."""
    soup = BeautifulSoup(html, "html.parser")
    meta = soup.find("meta", attrs={"http-equiv": re.compile("refresh", re.IGNORECASE)})
    if meta is not None:
        match = META_REFRESH_RE.search(meta.get("content") or "")
        if match:
            return urljoin(page_url, match.group(1).strip().strip("'\""))
    match = JS_REDIRECT_RE.search(html)
    if match:
        return urljoin(page_url, match.group(1))
    return None


def parse_index(html: str, base_url: str) -> list[LetterSummary]:
    """Parse the letter overview (`/iserv/parentletter/parent/index`)."""
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", id="crud-table")
    if table is None:
        raise UnexpectedPage("letter table not found")
    letters: list[LetterSummary] = []
    body = table.find("tbody") or table
    for row in body.find_all("tr"):
        anchor = None
        match = None
        for candidate in row.find_all("a", href=True):
            match = SHOW_LINK_RE.search(candidate["href"])
            if match:
                anchor = candidate
                break
        if anchor is None or match is None:
            continue
        cells = row.find_all("td", recursive=False)
        published = None
        for cell in cells:
            stamp = (cell.get("data-sort") or "").strip()
            if stamp.isdigit() and len(stamp) >= 9:
                published = datetime.fromtimestamp(int(stamp), UTC)
        letters.append(
            LetterSummary(
                letter_id=match.group(1),
                child_id=match.group(2),
                title=_clean(anchor.get_text(" ")),
                child=_clean(cells[2].get_text(" ")) if len(cells) > 2 else "",
                sender=_clean(cells[3].get_text(" ")) if len(cells) > 3 else "",
                published=published,
                unread=row.find(class_="parent-index-table-unread") is not None,
                url=urljoin(base_url, anchor["href"]),
            )
        )
    return letters


def _header_values(soup: BeautifulSoup) -> dict[str, str]:
    values: dict[str, str] = {}
    for label in soup.select("td.pr-2 > strong"):
        cell = label.find_parent("td")
        value_cell = cell.find_next_sibling("td") if cell is not None else None
        if value_cell is not None:
            values[_clean(label.get_text())] = _clean(value_cell.get_text(" "))
    return values


BLOCK_TAGS = ["p", "li", "div", "h1", "h2", "h3", "h4", "tr"]


def _body_text(container: Tag) -> str:
    """Plain text with one line per paragraph and line break."""
    for br in container.find_all("br"):
        br.replace_with("\n")
    blocks = [b for b in container.find_all(BLOCK_TAGS) if b.find(BLOCK_TAGS) is None]
    parts = [b.get_text("") for b in blocks] if blocks else [container.get_text("")]
    lines = [_clean(line) for part in parts for line in part.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def parse_letter(html: str, base_url: str) -> LetterDetail:
    """Parse a letter page (`/iserv/parentletter/parent/show/<letter>/<child>`)."""
    soup = BeautifulSoup(html, "html.parser")
    body = soup.find("div", class_="parent-letter-body")
    if body is None:
        raise UnexpectedPage("letter body not found")
    heading = soup.find("h2", class_="translatable-content")
    header = _header_values(soup)

    attachments: list[Attachment] = []
    box = soup.find("div", class_="attachments")
    if box is not None:
        for anchor in box.find_all("a", href=True):
            match = ATTACHMENT_RE.search(anchor["href"])
            if not match:
                continue
            row = anchor.find_parent("tr")
            size_cell = row.find("td", class_="text-secondary") if row is not None else None
            attachments.append(
                Attachment(
                    attachment_id=match.group(1),
                    name=_clean(anchor.get_text(" ")) or match.group(1),
                    size=_clean(size_cell.get_text()).strip("()") if size_cell else "",
                    url=urljoin(base_url, anchor["href"]),
                )
            )

    requested = False
    still_open = False
    for mark in soup.find_all(attrs={"confirmation-type": True}):
        kind = (mark.get("confirmation-type") or "").strip().lower()
        if kind in ("", "none"):
            continue
        requested = True
        if not mark.has_attr("disabled"):
            still_open = True

    return LetterDetail(
        title=_clean(heading.get_text(" ")) if heading is not None else "",
        child=header.get(LABEL_CHILD, ""),
        recipients=header.get(LABEL_RECIPIENTS, ""),
        sender=header.get(LABEL_SENDER, ""),
        more_senders=header.get(LABEL_MORE_SENDERS, ""),
        sent=parse_date_time(header.get(LABEL_SENT, "")),
        deadline=parse_date_time(header.get(LABEL_DEADLINE, "")),
        text=_body_text(body),
        attachments=attachments,
        response_requested=requested,
        response_open=still_open,
    )


class IServClient:
    """Signs in to IServ and reads parent letters. GET only after the sign-in."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        username: str,
        password: str,
    ) -> None:
        """Store the session (must have its own cookie jar) and credentials."""
        self._session = session
        self.base_url = normalize_url(base_url)
        self._username = username
        self._password = password

    @property
    def host(self) -> str:
        """Host name of the server."""
        return urlsplit(self.base_url).netloc

    def _logged_in(self) -> bool:
        return any(cookie.key == SESSION_COOKIE for cookie in self._session.cookie_jar)

    async def _request(
        self, method: str, url: str, data: dict[str, str] | None = None
    ) -> tuple[str, str]:
        """Send a request, follow HTTP redirects; return (final URL, text)."""
        target = urljoin(self.base_url, url)
        if urlsplit(target).netloc != self.host:
            raise UnexpectedPage("redirect to another host")
        try:
            async with self._session.request(
                method, target, data=data, timeout=TIMEOUT, allow_redirects=True
            ) as response:
                if response.status >= 500:
                    raise CannotConnect(f"server answered {response.status}")
                if response.status == 404:
                    raise UnexpectedPage(f"{urlsplit(target).path} not found")
                return str(response.url), await response.text()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CannotConnect(str(err)) from err

    async def async_login(self) -> None:
        """Sign in with user name and password."""
        self._session.cookie_jar.clear()
        url, html = await self._request("GET", HOME_PATH)
        form = find_login_form(html, url)
        if form is None:
            raise UnexpectedPage("login form not found")
        action, fields = form
        fields["_username"] = self._username
        fields["_password"] = self._password
        if "_remember_me" in fields:
            fields["_remember_me"] = "on"
        url, html = await self._request("POST", action, data=fields)
        if LOGIN_FAILED_MARKER in html:
            raise InvalidAuth
        if is_two_factor_page(html):
            raise TwoFactorRequired
        for _ in range(MAX_CLIENT_REDIRECTS):
            if self._logged_in():
                break
            target = find_client_redirect(html, url)
            if target is None:
                break
            url, html = await self._request("GET", target)
        if not self._logged_in():
            if find_login_form(html, url) is not None:
                raise InvalidAuth
            raise UnexpectedPage("no session after sign-in")

    async def _get_page(self, path: str) -> tuple[str, str]:
        """GET a module page; sign in again once if the session has expired."""
        if not self._logged_in():
            await self.async_login()
        url, html = await self._request("GET", path)
        if "/iserv/auth/" in urlsplit(url).path or has_login_form(html):
            _LOGGER.debug("Session expired, signing in again")
            await self.async_login()
            url, html = await self._request("GET", path)
            if has_login_form(html):
                raise InvalidAuth
        return url, html

    async def async_get_letters(self) -> list[LetterSummary]:
        """Return all letters of the overview, newest first."""
        _, html = await self._get_page(INDEX_PATH)
        letters = parse_index(html, self.base_url)
        epoch = datetime.min.replace(tzinfo=UTC)
        return sorted(letters, key=lambda letter: letter.published or epoch, reverse=True)

    async def async_get_letter(self, letter: LetterSummary) -> LetterDetail:
        """Return the content of one letter."""
        _, html = await self._get_page(letter.url)
        return parse_letter(html, self.base_url)

    async def async_get_attachment(self, attachment: Attachment) -> tuple[bytes, str | None, str]:
        """Download an attachment; return bytes, server file name and content type."""
        if not self._logged_in():
            await self.async_login()
        try:
            async with self._session.get(
                attachment.url, timeout=TIMEOUT, allow_redirects=True
            ) as response:
                if response.status >= 400:
                    raise CannotConnect(f"attachment answered {response.status}")
                if response.content_type == "text/html":
                    raise UnexpectedPage("attachment returned a web page")
                if (response.content_length or 0) > MAX_ATTACHMENT_BYTES:
                    raise UnexpectedPage("attachment too large")
                data = await response.content.read(MAX_ATTACHMENT_BYTES + 1)
                if len(data) > MAX_ATTACHMENT_BYTES:
                    raise UnexpectedPage("attachment too large")
                return data, _file_name(response.headers), response.content_type
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CannotConnect(str(err)) from err


def _file_name(headers: Any) -> str | None:
    disposition = headers.get("Content-Disposition") or ""
    match = re.search(r"filename\*=UTF-8''([^;]+)", disposition, re.IGNORECASE)
    if match:
        return unquote(match.group(1)).strip('"')
    match = re.search(r'filename="?([^";]+)"?', disposition, re.IGNORECASE)
    return match.group(1) if match else None
