"""Tests for JMAPCoordinator state handling, auth errors, and lifecycle."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.jmap import async_setup_entry, async_unload_entry
from custom_components.jmap.const import (
    CONF_POLL_INTERVAL,
    CONF_SERVER_URL,
    CONF_TOKEN,
    CONF_USE_PUSH,
    DOMAIN,
    EVENT_EMAIL_DELETED,
    EVENT_NEW_EMAIL,
)
from custom_components.jmap.coordinator import JMAPCoordinator
from custom_components.jmap.jmap_client import (
    Email,
    EmailAddress,
    JMAPAuthError,
    JMAPError,
    Mailbox,
)


def _make_hass_and_entry(use_push: bool = False):
    loop = asyncio.get_running_loop()
    fired: list[tuple[str, dict]] = []

    bus = SimpleNamespace(
        async_fire=lambda event_type, data=None: fired.append((event_type, data or {})),
        async_listen_once=MagicMock(return_value=lambda: None),
    )
    hass = SimpleNamespace(
        loop=loop,
        bus=bus,
        is_stopping=False,
        async_create_task=lambda coro, *a, **kw: loop.create_task(coro),
        async_create_background_task=lambda coro, *a, **kw: loop.create_task(coro),
    )
    unload_callbacks = []
    start_reauth = MagicMock()
    entry = SimpleNamespace(
        entry_id="entry-1",
        title="user@example.org",
        state=ConfigEntryState.SETUP_IN_PROGRESS,
        pref_disable_polling=False,
        data={CONF_POLL_INTERVAL: 60, CONF_USE_PUSH: use_push},
        options={},
        async_on_unload=lambda cb: unload_callbacks.append(cb),
        async_start_reauth=start_reauth,
        async_start_reauth_if_available=start_reauth,
        async_create_background_task=lambda _hass, coro, *a, **kw: loop.create_task(coro),
    )
    return hass, entry, fired, unload_callbacks


def _mailbox(
    mb_id: str = "inbox", role: str | None = "inbox", unread: int = 1, total: int = 1
) -> Mailbox:
    return Mailbox(
        id=mb_id,
        name=mb_id.title(),
        role=role,
        parent_id=None,
        total_emails=total,
        unread_emails=unread,
        total_threads=total,
        unread_threads=unread,
    )


def _email(eid: str, subject: str = "Alert") -> Email:
    return Email(
        id=eid,
        thread_id=f"t-{eid}",
        blob_id=f"b-{eid}",
        mailbox_ids=["inbox"],
        keywords={},
        from_=[EmailAddress(email="sender@example.org", name="Sender")],
        to=[EmailAddress(email="user@example.org")],
        cc=[],
        subject=subject,
        received_at="2026-01-01T00:00:00Z",
        sent_at="2026-01-01T00:00:00Z",
        size=100,
        preview="Preview",
        has_attachment=False,
        message_id=[f"<{eid}@example.org>"],
    )


@pytest.mark.asyncio
async def test_failed_email_get_keeps_old_state_and_replays_events_on_recovery():
    hass, entry, fired, _ = _make_hass_and_entry(use_push=False)

    changes_calls: list[str] = []

    async def email_changes(since_state: str):
        changes_calls.append(since_state)
        if since_state == "s0":
            return ("s1", ["e2"], [], ["e1"])
        return (since_state, [], [], [])

    client = MagicMock()
    client.list_mailboxes = AsyncMock(
        return_value={"inbox": _mailbox(unread=2, total=2)}
    )
    client.email_changes = AsyncMock(side_effect=email_changes)
    client.get_emails = AsyncMock(
        side_effect=[JMAPError("connection lost"), [_email("e2", "Doorbell")]]
    )
    client.query_emails = AsyncMock(return_value=[_email("e2", "Doorbell")])

    coord = JMAPCoordinator(hass, entry, client)
    coord._email_state = "s0"

    with pytest.raises(UpdateFailed):
        await coord._async_update_data()

    assert fired == []
    assert coord._email_state == "s0"

    data = await coord._async_update_data()
    assert changes_calls == ["s0", "s0"]
    assert data["state"] == "s1"
    assert coord._email_state == "s1"

    new_events = [d for ev, d in fired if ev == EVENT_NEW_EMAIL]
    del_events = [d for ev, d in fired if ev == EVENT_EMAIL_DELETED]
    assert [e["email_id"] for e in new_events] == ["e2"]
    assert [e["email_id"] for e in del_events] == ["e1"]


@pytest.mark.asyncio
async def test_failed_inbox_query_does_not_drop_or_duplicate_events():
    hass, entry, fired, _ = _make_hass_and_entry(use_push=False)

    client = MagicMock()
    client.list_mailboxes = AsyncMock(
        return_value={"inbox": _mailbox(unread=1, total=1)}
    )
    client.email_changes = AsyncMock(
        side_effect=lambda s: ("s1", ["e3"], [], []) if s == "s0" else (s, [], [], [])
    )
    client.get_emails = AsyncMock(return_value=[_email("e3", "Package")])
    client.query_emails = AsyncMock(
        side_effect=[JMAPError("temporary 503"), [_email("e3", "Package")]]
    )

    coord = JMAPCoordinator(hass, entry, client)
    coord._email_state = "s0"

    with pytest.raises(UpdateFailed):
        await coord._async_update_data()

    assert fired == []
    assert coord._email_state == "s0"

    await coord._async_update_data()
    new_events = [d for ev, d in fired if ev == EVENT_NEW_EMAIL]
    assert [e["email_id"] for e in new_events] == ["e3"]
    assert coord._email_state == "s1"


@pytest.mark.asyncio
async def test_overlapping_refreshes_do_not_duplicate_deletions_or_regress_state():
    hass, entry, fired, _ = _make_hass_and_entry(use_push=False)

    first_in_get = asyncio.Event()
    release_first = asyncio.Event()
    changes_calls: list[str] = []

    async def email_changes(since_state: str):
        changes_calls.append(since_state)
        if since_state == "s0":
            return ("s1", ["e2"], [], ["e1"])
        return ("s2", [], [], [])

    async def get_emails(ids: list[str]):
        if not first_in_get.is_set():
            first_in_get.set()
            await release_first.wait()
        return [_email(i) for i in ids]

    client = MagicMock()
    client.list_mailboxes = AsyncMock(
        return_value={"inbox": _mailbox(unread=1, total=1)}
    )
    client.email_changes = AsyncMock(side_effect=email_changes)
    client.get_emails = AsyncMock(side_effect=get_emails)
    client.query_emails = AsyncMock(return_value=[_email("e2")])

    coord = JMAPCoordinator(hass, entry, client)
    coord._email_state = "s0"

    t1 = asyncio.create_task(coord._async_update_data())
    await first_in_get.wait()
    t2 = asyncio.create_task(coord._async_update_data())
    await asyncio.sleep(0.01)
    release_first.set()

    await asyncio.gather(t1, t2)

    del_events = [d for ev, d in fired if ev == EVENT_EMAIL_DELETED]
    new_events = [d for ev, d in fired if ev == EVENT_NEW_EMAIL]
    assert [e["email_id"] for e in new_events] == ["e2"]
    assert [e["email_id"] for e in del_events] == ["e1"]
    assert changes_calls == ["s0", "s1"]
    assert coord._email_state == "s2"


@pytest.mark.asyncio
async def test_auth_failure_during_refresh_triggers_reauth_and_first_refresh_raises_auth_failed():
    hass, entry, _, _ = _make_hass_and_entry(use_push=False)

    client = MagicMock()
    client.list_mailboxes = AsyncMock(side_effect=JMAPAuthError("401 Unauthorized"))

    coord = JMAPCoordinator(hass, entry, client)

    await coord.async_refresh()
    entry.async_start_reauth.assert_called_once_with(hass)

    with pytest.raises(ConfigEntryAuthFailed):
        await coord.async_config_entry_first_refresh()


@pytest.mark.asyncio
async def test_failed_first_refresh_does_not_leak_push_task():
    hass, entry, _, _ = _make_hass_and_entry(use_push=True)
    hass.data = {}
    entry.data = {
        CONF_SERVER_URL: "https://mail.example.org",
        CONF_TOKEN: "tok",
        CONF_POLL_INTERVAL: 60,
        CONF_USE_PUSH: True,
    }

    push_started = False

    async def fake_event_source():
        nonlocal push_started
        push_started = True
        await asyncio.sleep(60)
        yield {}

    client = MagicMock()
    client.connect = AsyncMock()
    client.list_mailboxes = AsyncMock(
        side_effect=[{"inbox": _mailbox()}, JMAPError("first refresh failed")]
    )
    client.get_state = AsyncMock(return_value="s0")
    client.query_emails = AsyncMock(return_value=[])
    client.event_source = fake_event_source

    created_coordinators: list[JMAPCoordinator] = []
    orig_init = JMAPCoordinator.__init__

    def track_init(self, *a, **kw):
        orig_init(self, *a, **kw)
        created_coordinators.append(self)

    with (
        patch("custom_components.jmap.async_get_clientsession", return_value=MagicMock()),
        patch("custom_components.jmap.JMAPClient", return_value=client),
        patch.object(JMAPCoordinator, "__init__", track_init),
    ):
        with pytest.raises(ConfigEntryNotReady):
            await async_setup_entry(hass, entry)

    await asyncio.sleep(0)
    try:
        assert not push_started, "push loop must not start before first refresh succeeds"
        assert created_coordinators[0]._push_task is None
    finally:
        await created_coordinators[0].async_shutdown()


@pytest.mark.asyncio
async def test_coordinator_shutdown_cancels_polling_timer_and_sets_shutdown_flag():
    hass, entry, _, _ = _make_hass_and_entry(use_push=False)
    client = MagicMock()
    coord = JMAPCoordinator(hass, entry, client)

    unsub = coord.async_add_listener(lambda: None)
    assert coord._unsub_refresh is not None

    await coord.async_shutdown()
    try:
        assert coord._shutdown_requested is True
        assert coord._unsub_refresh is None
    finally:
        unsub()


@pytest.mark.asyncio
async def test_unload_entry_keeps_coordinator_and_services_when_platform_unload_fails():
    hass, entry, _, _ = _make_hass_and_entry(use_push=False)
    coord = MagicMock()
    coord.async_shutdown = AsyncMock()
    hass.data = {DOMAIN: {entry.entry_id: coord}}
    hass.config_entries = SimpleNamespace(
        async_unload_platforms=AsyncMock(return_value=False)
    )
    hass.services = SimpleNamespace(async_remove=MagicMock())

    result = await async_unload_entry(hass, entry)
    assert result is False
    assert entry.entry_id in hass.data[DOMAIN]
    coord.async_shutdown.assert_not_awaited()
    hass.services.async_remove.assert_not_called()
