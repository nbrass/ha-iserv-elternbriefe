"""Tests of the IServ client against a small fake IServ server."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from custom_components.iserv_elternbriefe.api import (
    CannotConnect,
    InvalidAuth,
    IServClient,
    TwoFactorRequired,
    UnexpectedPage,
    _file_name,
    find_client_redirect,
    normalize_url,
    parse_date_time,
    parse_index,
    parse_letter,
)

FIXTURES = Path(__file__).parent / "fixtures"
LETTER_A = "aaaa1111-0000-4000-8000-000000000001"
LETTER_B = "bbbb2222-0000-4000-8000-000000000002"


def page(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeIServ:
    """Imitates the sign-in and the parent letter pages."""

    def __init__(self) -> None:
        self.sessions: set[str] = set()
        self.logins = 0
        self.posts: list[str] = []
        self.app = web.Application()
        r = self.app.router
        r.add_get("/iserv/", self.home)
        r.add_get("/iserv/auth/login", self.login_page)
        r.add_post("/iserv/auth/login", self.login)
        r.add_get("/iserv/auth/finish", self.finish)
        r.add_get("/iserv/parentletter/parent/index", self.index)
        r.add_get("/iserv/parentletter/parent/show/{letter}/{child}", self.show)
        r.add_get("/iserv/parentletter/attachment/{id}", self.attachment)
        r.add_get("/iserv/broken", self.broken)

    def _ok(self, request: web.Request) -> bool:
        return request.cookies.get("IServSession") in self.sessions

    async def home(self, request: web.Request) -> web.Response:
        if self._ok(request):
            return web.Response(text="<html>Start</html>", content_type="text/html")
        return web.Response(text=page("login.html"), content_type="text/html")

    async def login_page(self, request: web.Request) -> web.Response:
        return web.Response(text=page("login.html"), content_type="text/html")

    async def login(self, request: web.Request) -> web.Response:
        form = await request.post()
        self.posts.append(request.path_qs)
        assert form["_csrf_token"] == "abc123"
        assert form["_remember_me"] == "on"
        if form["_username"] == "zwei":
            return web.Response(text=page("two_factor.html"), content_type="text/html")
        if form["_username"] == "leer":
            return web.Response(text="<html>nichts</html>", content_type="text/html")
        if form["_username"] == "eltern" and form["_password"] == "geheim":
            return web.Response(text=page("redirect.html"), content_type="text/html")
        return web.Response(text=page("login_failed.html"), content_type="text/html")

    async def finish(self, request: web.Request) -> web.Response:
        self.logins += 1
        token = f"s{self.logins}"
        self.sessions.add(token)
        response = web.HTTPFound("/iserv/")
        response.set_cookie("IServSession", token)
        raise response

    async def index(self, request: web.Request) -> web.Response:
        if not self._ok(request):
            raise web.HTTPFound("/iserv/auth/login")
        return web.Response(text=page("index.html"), content_type="text/html")

    async def show(self, request: web.Request) -> web.Response:
        if not self._ok(request):
            raise web.HTTPFound("/iserv/auth/login")
        name = (
            "letter_response.html"
            if request.match_info["letter"] == LETTER_A
            else ("letter_plain.html")
        )
        return web.Response(text=page(name), content_type="text/html")

    async def attachment(self, request: web.Request) -> web.Response:
        if request.match_info["id"].endswith("1"):
            return web.Response(
                body=b"%PDF-1.4",
                content_type="application/pdf",
                headers={
                    "Content-Disposition": "attachment; filename*=UTF-8''Wandertag%202026.pdf"
                },
            )
        if request.match_info["id"].endswith("2"):
            return web.Response(body=b"\xff\xd8", content_type="image/jpeg")
        return web.Response(text="<html>Fehler</html>", content_type="text/html")

    async def broken(self, request: web.Request) -> web.Response:
        return web.Response(status=503)


@pytest.fixture
async def server(socket_enabled):
    fake = FakeIServ()
    test_server = TestServer(fake.app)
    await test_server.start_server()
    test_server.fake = fake
    yield test_server
    await test_server.close()


@pytest.fixture
async def session():
    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
        yield client


def make_client(session, server, user="eltern", password="geheim") -> IServClient:
    return IServClient(session, str(server.make_url("/")), user, password)


async def test_login_and_letters(session, server) -> None:
    client = make_client(session, server)
    letters = await client.async_get_letters()
    assert [letter.title for letter in letters] == [
        "Wandertag Klasse 5",
        "Wandertag Klasse 5",
        "Elternabend",
    ]
    first = letters[0]
    assert first.letter_id == LETTER_A
    assert first.child == "Anna Beispiel"
    assert first.sender == "Erika Lehrerin"
    assert first.unread is True
    assert letters[1].unread is False
    assert first.published == datetime(2026, 12, 2, 8, 0, tzinfo=UTC)
    assert {letter.child_id[-1] for letter in letters} == {"1", "2"}
    assert server.fake.logins == 1
    assert server.fake.posts == ["/iserv/auth/login?_target_path=/iserv/"]


async def test_letter_detail(session, server) -> None:
    client = make_client(session, server)
    letters = await client.async_get_letters()
    detail = await client.async_get_letter(letters[0])
    assert detail.title == "Wandertag Klasse 5"
    assert detail.deadline == datetime(2026, 12, 16, 20, 0)
    assert detail.sent == datetime(2026, 12, 2, 11, 0)
    assert detail.more_senders == "Paul Lehrer"
    assert detail.recipients == "Klasse 05A"
    assert detail.response_requested and detail.response_open
    assert "am 18.12.2026 wandern wir" in detail.text
    assert detail.text.startswith("Liebe Eltern,")
    assert [a.name for a in detail.attachments] == ["Wandertag 2026.pdf", "696F247C-4A59"]
    assert detail.attachments[0].size == "220.78 KB"

    plain = await client.async_get_letter(letters[2])
    assert plain.deadline is None
    assert plain.response_requested is False
    assert plain.attachments == []
    assert plain.text == "Der Elternabend ist am 3.6.2025.\nBis dann"


async def test_attachments(session, server) -> None:
    client = make_client(session, server)
    detail = await client.async_get_letter((await client.async_get_letters())[0])
    data, name, kind = await client.async_get_attachment(detail.attachments[0])
    assert (data, name, kind) == (b"%PDF-1.4", "Wandertag 2026.pdf", "application/pdf")
    data, name, kind = await client.async_get_attachment(detail.attachments[1])
    assert (name, kind) == (None, "image/jpeg")
    broken = detail.attachments[0].__class__(
        "x0", "x", "", str(server.make_url("/x/attachment/x0"))
    )
    with pytest.raises(CannotConnect):
        await client.async_get_attachment(broken)


async def test_attachment_html_and_new_login(session, server) -> None:
    client = make_client(session, server)
    detail = parse_letter(page("letter_response.html"), str(server.make_url("/")))
    html_attachment = detail.attachments[0].__class__(
        "dddd3", "x", "", str(server.make_url("/iserv/parentletter/attachment/dddd3"))
    )
    with pytest.raises(UnexpectedPage):
        await client.async_get_attachment(html_attachment)
    assert server.fake.logins == 1


async def test_session_expired(session, server) -> None:
    client = make_client(session, server)
    await client.async_get_letters()
    server.fake.sessions.clear()
    letters = await client.async_get_letters()
    assert len(letters) == 3
    assert server.fake.logins == 2


@pytest.mark.parametrize(
    ("user", "password", "error"),
    [
        ("eltern", "falsch", InvalidAuth),
        ("zwei", "geheim", TwoFactorRequired),
        ("leer", "geheim", UnexpectedPage),
    ],
)
async def test_login_errors(session, server, user, password, error) -> None:
    client = make_client(session, server, user, password)
    with pytest.raises(error):
        await client.async_get_letters()


async def test_cannot_connect(session, server) -> None:
    client = make_client(session, server)
    with pytest.raises(CannotConnect):
        await client._request("GET", "/iserv/broken")
    url = str(server.make_url("/"))
    await server.close()
    with pytest.raises(CannotConnect):
        await IServClient(session, url, "eltern", "geheim").async_get_letters()


async def test_other_host_and_404(session, server) -> None:
    client = make_client(session, server)
    with pytest.raises(UnexpectedPage):
        await client._request("GET", "https://example.org/")
    with pytest.raises(UnexpectedPage):
        await client._request("GET", "/nicht-da")


def test_helpers() -> None:
    assert normalize_url("schule.de/iserv/") == "https://schule.de"
    assert normalize_url(" http://schule.de:8443/x ") == "http://schule.de:8443"
    with pytest.raises(ValueError):
        normalize_url("https://")
    assert parse_date_time("31.02.2026") is None
    assert parse_date_time("") is None
    assert parse_date_time("1.2.2026") == datetime(2026, 2, 1)
    assert find_client_redirect(
        '<script>window.location.href = "/iserv/x"</script>', "https://a.de/"
    ) == ("https://a.de/iserv/x")
    assert find_client_redirect("<html></html>", "https://a.de/") is None
    assert _file_name({"Content-Disposition": 'attachment; filename="a b.pdf"'}) == "a b.pdf"
    assert _file_name({}) is None
    with pytest.raises(UnexpectedPage):
        parse_index("<html></html>", "https://a.de")
    with pytest.raises(UnexpectedPage):
        parse_letter("<html></html>", "https://a.de")


def test_answered_letter() -> None:
    detail = parse_letter(page("letter_answered.html"), "https://a.de")
    assert detail.response_requested is True
    assert detail.response_open is False
