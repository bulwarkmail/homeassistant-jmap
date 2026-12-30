"""Unit tests for the JMAP client against an in-process fake server."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import ClientTimeout, web
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ConfigEntryNotReady

from custom_components.jmap import async_setup_entry
from custom_components.jmap.const import CONF_SERVER_URL, CONF_TOKEN
from custom_components.jmap.jmap_client import (
    JMAPAuthError,
    JMAPClient,
    JMAPError,
    JMAPMethodError,
)


@pytest.mark.asyncio
async def test_connect_with_bearer_token(fake_jmap_server, http_session):
    client = JMAPClient(
        http_session,
        server_url=str(fake_jmap_server.make_url("")),
        token="test-token",
    )
    session = await client.connect()
    assert session.username == "you@example.com"
    assert session.primary_account_id == "acct1"
    assert session.event_source_url.endswith("/sse")


@pytest.mark.asyncio
async def test_connect_with_basic_auth(fake_jmap_server, http_session):
    client = JMAPClient(
        http_session,
        server_url=str(fake_jmap_server.make_url("")),
        username="you",
        password="secret",
    )
    session = await client.connect()
    assert session.username == "you@example.com"


@pytest.mark.asyncio
async def test_invalid_auth_raises(fake_jmap_server, http_session):
    client = JMAPClient(
        http_session,
        server_url=str(fake_jmap_server.make_url("")),
        token="wrong",
    )
    with pytest.raises(JMAPAuthError):
        await client.connect()


@pytest.mark.asyncio
async def test_list_mailboxes(fake_jmap_server, http_session):
    client = JMAPClient(
        http_session,
        server_url=str(fake_jmap_server.make_url("")),
        token="test-token",
    )
    await client.connect()
    boxes = await client.list_mailboxes()
    assert "inbox" in boxes
    assert boxes["inbox"].unread_emails == 1
    assert boxes["archive"].role == "archive"


@pytest.mark.asyncio
async def test_query_and_get_emails(fake_jmap_server, http_session):
    client = JMAPClient(
        http_session,
        server_url=str(fake_jmap_server.make_url("")),
        token="test-token",
    )
    await client.connect()
    emails = await client.query_emails(mailbox_id="inbox", limit=5)
    assert len(emails) == 1
    assert emails[0].subject == "Hello"
    assert emails[0].is_unread is True


@pytest.mark.asyncio
async def test_mark_read_and_flag(fake_jmap_server, http_session):
    client = JMAPClient(
        http_session,
        server_url=str(fake_jmap_server.make_url("")),
        token="test-token",
    )
    await client.connect()
    await client.mark_read("e1", True)
    await client.flag("e1", True)
    server_email = fake_jmap_server.state["emails"]["e1"]
    assert server_email["keywords"].get("$seen") is True
    assert server_email["keywords"].get("$flagged") is True


@pytest.mark.asyncio
async def test_archive_moves_to_archive_mailbox(fake_jmap_server, http_session):
    client = JMAPClient(
        http_session,
        server_url=str(fake_jmap_server.make_url("")),
        token="test-token",
    )
    await client.connect()
    await client.archive("e1")
    assert fake_jmap_server.state["emails"]["e1"]["mailboxIds"] == {"archive": True}


@pytest.mark.asyncio
async def test_send_email_round_trip(fake_jmap_server, http_session):
    client = JMAPClient(
        http_session,
        server_url=str(fake_jmap_server.make_url("")),
        token="test-token",
    )
    await client.connect()
    identities = await client.list_identities()
    result = await client.send_email(
        identity_id=identities[0]["id"],
        to=["alice@example.com"],
        subject="HA says hi",
        text="leak in laundry",
    )
    assert "created" in result


def _body_email(eid: str, text_body, html_body, values) -> dict:
    return {
        "id": eid,
        "blobId": f"b-{eid}",
        "threadId": f"t-{eid}",
        "mailboxIds": {"inbox": True},
        "keywords": {},
        "from": [{"email": "track@ups.example", "name": "UPS"}],
        "to": [{"email": "you@example.com"}],
        "cc": [],
        "subject": "Your parcel is on its way",
        "receivedAt": "2026-01-02T00:00:00Z",
        "sentAt": "2026-01-02T00:00:00Z",
        "size": 4096,
        "preview": "Tracking number",
        "hasAttachment": False,
        "messageId": [f"<{eid}@example.com>"],
        "textBody": text_body,
        "htmlBody": html_body,
        "bodyValues": values,
    }


async def _client(fake_jmap_server, http_session) -> JMAPClient:
    client = JMAPClient(
        http_session,
        server_url=str(fake_jmap_server.make_url("")),
        token="test-token",
    )
    await client.connect()
    return client


@pytest.mark.asyncio
async def test_get_email_with_body_returns_text_and_html(fake_jmap_server, http_session):
    fake_jmap_server.state["emails"]["p1"] = _body_email(
        "p1",
        [{"partId": "1", "type": "text/plain"}],
        [{"partId": "2", "type": "text/html"}],
        {
            "1": "Tracking number: 1Z999AA10123456784",
            "2": "<p>Tracking number: <b>1Z999AA10123456784</b></p>",
        },
    )
    client = await _client(fake_jmap_server, http_session)
    email = await client.get_email_with_body("p1", 65536)
    assert email is not None
    assert email["email_id"] == "p1"
    assert email["subject"] == "Your parcel is on its way"
    assert email["from"] == ["track@ups.example"]
    assert email["text"] == "Tracking number: 1Z999AA10123456784"
    assert email["html"] == "<p>Tracking number: <b>1Z999AA10123456784</b></p>"
    assert email["truncated"] is False


@pytest.mark.asyncio
async def test_get_email_with_body_turns_html_only_mail_into_text(
    fake_jmap_server, http_session
):
    # Without a text/plain alternative, textBody points at the HTML part (RFC 8621).
    html = (
        "<html><head><style>p { color: red }</style></head><body>"
        "<p>Hello&nbsp;Anna,</p><p>Tracking:<br/>1Z999AA10123456784</p>"
        "<script>alert(1)</script></body></html>"
    )
    fake_jmap_server.state["emails"]["p2"] = _body_email(
        "p2",
        [{"partId": "1", "type": "text/html"}],
        [{"partId": "1", "type": "text/html"}],
        {"1": html},
    )
    client = await _client(fake_jmap_server, http_session)
    email = await client.get_email_with_body("p2", 65536)
    assert email is not None
    assert email["text"] == "Hello Anna,\n\nTracking:\n1Z999AA10123456784"
    assert email["html"] == html


@pytest.mark.asyncio
async def test_get_email_with_body_cuts_long_bodies(fake_jmap_server, http_session):
    fake_jmap_server.state["emails"]["p3"] = _body_email(
        "p3",
        [{"partId": "1", "type": "text/plain"}],
        [{"partId": "1", "type": "text/plain"}],
        {"1": "x" * 5000},
    )
    client = await _client(fake_jmap_server, http_session)
    email = await client.get_email_with_body("p3", 100)
    assert email is not None
    assert email["text"] == "x" * 100
    assert email["html"] == ""
    assert email["truncated"] is True


@pytest.mark.asyncio
async def test_get_email_with_body_unknown_id(fake_jmap_server, http_session):
    client = await _client(fake_jmap_server, http_session)
    assert await client.get_email_with_body("nope", 65536) is None


@pytest.mark.asyncio
async def test_refused_email_set_actions_raise_method_error(fake_jmap_server, http_session):
    client = await _client(fake_jmap_server, http_session)

    with pytest.raises(JMAPMethodError, match="notFound"):
        await client.mark_read("missing", True)

    with pytest.raises(JMAPMethodError, match="invalidProperties"):
        await client.move("e1", "no-such-mailbox")

    with pytest.raises(JMAPMethodError, match="notFound"):
        await client.delete("missing")

    fake_jmap_server.state["fail_email_create"] = {
        "type": "invalidProperties",
        "description": "Draft rejected",
    }
    with pytest.raises(JMAPMethodError, match="Draft rejected"):
        await client.send_email(
            identity_id="id1",
            to=["alice@example.com"],
            subject="Test",
            text="Body",
        )


@pytest.mark.asyncio
async def test_event_source_backs_off_when_server_closes_stream_without_events(
    aiohttp_server, http_session
):
    hits = 0

    async def session_handler(request: web.Request) -> web.Response:
        base = str(request.url.with_path(""))
        return web.json_response(
            {
                "username": "you@example.org",
                "apiUrl": f"{base}/jmap",
                "downloadUrl": f"{base}/dl/{{blobId}}",
                "uploadUrl": f"{base}/upload/{{accountId}}",
                "eventSourceUrl": f"{base}/sse",
                "primaryAccounts": {"urn:ietf:params:jmap:mail": "acct1"},
                "capabilities": {},
            }
        )

    async def sse_handler(request: web.Request) -> web.Response:
        nonlocal hits
        hits += 1
        if hits <= 2:
            return web.Response(status=200, content_type="text/event-stream", text="")
        return web.Response(
            status=200,
            content_type="text/event-stream",
            text='event: state\ndata: {"changed":{"acct1":{"Email":"s1"}}}\n\n',
        )

    app = web.Application()
    app.router.add_get("/.well-known/jmap", session_handler)
    app.router.add_get("/sse", sse_handler)
    server = await aiohttp_server(app)

    client = JMAPClient(
        http_session,
        server_url=str(server.make_url("")),
        token="tok",
    )
    await client.connect()

    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    with patch("custom_components.jmap.jmap_client.asyncio.sleep", side_effect=fake_sleep):
        stream = client.event_source()
        first = await anext(stream)
        await stream.aclose()

    assert first["changed"]["acct1"]["Email"] == "s1"
    assert sleeps == [1.0, 2.0]


@pytest.mark.asyncio
async def test_timeouts_in_connect_invoke_and_upload_translate_to_jmap_error(
    aiohttp_server, http_session
):
    stall_mode = {"session": True, "jmap": False, "upload": False}

    async def session_handler(request: web.Request) -> web.Response:
        if stall_mode["session"]:
            await asyncio.sleep(5)
        base = str(request.url.with_path(""))
        return web.json_response(
            {
                "username": "you@example.org",
                "apiUrl": f"{base}/jmap",
                "downloadUrl": f"{base}/dl/{{blobId}}",
                "uploadUrl": f"{base}/upload/{{accountId}}",
                "eventSourceUrl": f"{base}/sse",
                "primaryAccounts": {"urn:ietf:params:jmap:mail": "acct1"},
                "capabilities": {},
            }
        )

    async def jmap_handler(request: web.Request) -> web.Response:
        if stall_mode["jmap"]:
            await asyncio.sleep(5)
        return web.json_response({"methodResponses": []})

    async def upload_handler(request: web.Request) -> web.Response:
        if stall_mode["upload"]:
            await asyncio.sleep(5)
        return web.json_response({"blobId": "b1", "type": "text/plain", "size": 2})

    app = web.Application()
    app.router.add_get("/.well-known/jmap", session_handler)
    app.router.add_post("/jmap", jmap_handler)
    app.router.add_post("/upload/{accountId}", upload_handler)
    server = await aiohttp_server(app)

    fast_timeout = ClientTimeout(total=0.05)
    with patch("custom_components.jmap.jmap_client.DEFAULT_TIMEOUT", fast_timeout):
        hass = SimpleNamespace(
            loop=asyncio.get_running_loop(),
            bus=SimpleNamespace(async_fire=MagicMock(), async_listen_once=MagicMock()),
            data={},
            is_stopping=False,
        )
        entry = SimpleNamespace(
            entry_id="entry-timeout",
            title="you@example.org",
            state=ConfigEntryState.SETUP_IN_PROGRESS,
            data={CONF_SERVER_URL: str(server.make_url("")), CONF_TOKEN: "tok"},
            options={},
            async_on_unload=MagicMock(),
        )
        with patch(
            "custom_components.jmap.async_get_clientsession",
            return_value=http_session,
        ):
            with pytest.raises(ConfigEntryNotReady):
                await async_setup_entry(hass, entry)

        stall_mode["session"] = False
        stall_mode["jmap"] = True
        stall_mode["upload"] = True
        client = JMAPClient(
            http_session,
            server_url=str(server.make_url("")),
            token="tok",
        )
        await client.connect()
        with pytest.raises(JMAPError, match="timed out"):
            await client.invoke([["Mailbox/get", {"accountId": "acct1"}, "c1"]])
        with pytest.raises(JMAPError, match="timed out"):
            await client.upload_blob(b"hi", "text/plain")


@pytest.mark.asyncio
async def test_send_email_maps_custom_headers_to_rfc8621_properties(
    fake_jmap_server, http_session
):
    client = await _client(fake_jmap_server, http_session)
    await client.send_email(
        identity_id="id1",
        to=["alice@example.org"],
        subject="Re: Alert",
        text="Acknowledged",
        headers={
            "In-Reply-To": "<orig@example.org>",
            "References": "<root@example.org> <orig@example.org>",
            "X-Automation": "doorbell",
            "MIME-Version": "1.0",
            "Content-Language": "de",
        },
    )
    created_email = fake_jmap_server.state["emails"]["e2"]
    assert "headers" not in created_email
    assert created_email["inReplyTo"] == ["orig@example.org"]
    assert created_email["references"] == ["root@example.org", "orig@example.org"]
    assert created_email["header:X-Automation"] == "doorbell"
    assert "header:MIME-Version" not in created_email
    assert "header:Content-Language" not in created_email

