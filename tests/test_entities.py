"""Tests for JMAP notify, sensor, and binary_sensor entities."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.jmap.binary_sensor import MailboxHasUnreadBinary
from custom_components.jmap.jmap_client import JMAPError, Mailbox
from custom_components.jmap.notify import JMAPNotifyEntity


@pytest.mark.asyncio
async def test_notify_entity_send_message_defaults_to_account_identity_and_wraps_errors():
    client = MagicMock()
    client.list_identities = AsyncMock(
        return_value=[{"id": "id1", "name": "Home", "email": "home@example.org"}]
    )
    client.send_email = AsyncMock(return_value={"created": {"submission": {"id": "s1"}}})

    coord = SimpleNamespace(
        hass=SimpleNamespace(
            config=SimpleNamespace(
                config_dir="/tmp", allowlist_external_dirs=set(), media_dirs={}
            )
        ),
        entry=SimpleNamespace(
            entry_id="e1", title="home@example.org", data={}, options={}
        ),
        client=client,
    )
    entity = JMAPNotifyEntity(coord)

    await entity.async_send_message(message="Water leak detected", title="Leak alert")
    client.send_email.assert_awaited_once()
    kwargs = client.send_email.call_args.kwargs
    assert kwargs["to"] == ["home@example.org"]
    assert kwargs["subject"] == "Leak alert"
    assert kwargs["text"] == "Water leak detected"

    client.send_email.side_effect = JMAPError("submission rejected")
    with pytest.raises(HomeAssistantError, match="submission rejected"):
        await entity.async_send_message(message="Retry", title="Leak alert")


def test_mailbox_has_unread_binary_becomes_unavailable_when_mailbox_disappears():
    coord = SimpleNamespace(
        entry=SimpleNamespace(entry_id="e1", title="home@example.org"),
        last_update_success=True,
        data={
            "mailboxes": {
                "mb-receipts": Mailbox("mb-receipts", "Receipts", None, None, 1, 1, 1, 1)
            }
        },
    )
    sensor = MailboxHasUnreadBinary(coord, "mb-receipts")
    assert sensor.available is True
    assert sensor.is_on is True

    coord.data = {"mailboxes": {}}
    assert sensor.available is False


@pytest.mark.asyncio
async def test_register_devices_uses_async_entries_for_config_entry():
    from unittest.mock import patch

    from custom_components.jmap import _register_devices
    from custom_components.jmap.const import (
        CONF_MONITORED_MAILBOXES,
        CONF_SERVER_URL,
        DOMAIN,
    )

    removed: list[str] = []
    created: list[dict] = []

    class StrictDevice:
        def __init__(self, device_id: str, identifiers: set[tuple[str, str]]):
            self.id = device_id
            self.identifiers = identifiers

        @property
        def config_entries(self):
            raise AssertionError("deprecated device.config_entries should not be accessed")

    class StrictRegistry:
        @property
        def devices(self):
            raise AssertionError("deprecated registry.devices should not be accessed")

        def async_get_or_create(self, **kwargs):
            created.append(kwargs)
            return SimpleNamespace(id=f"dev-{len(created)}")

        def async_remove_device(self, device_id: str):
            removed.append(device_id)

    registry = StrictRegistry()
    entry = SimpleNamespace(
        entry_id="entry-1",
        title="home@example.org",
        data={CONF_SERVER_URL: "https://mail.example.org"},
        options={CONF_MONITORED_MAILBOXES: ["mb-receipts"]},
    )
    coord = SimpleNamespace(
        data={
            "mailboxes": {
                "mb-inbox": Mailbox("mb-inbox", "Inbox", "inbox", None, 1, 1, 1, 1),
                "mb-receipts": Mailbox("mb-receipts", "Receipts", None, None, 2, 0, 2, 0),
                "mb-stale": Mailbox("mb-stale", "Archive", "archive", None, 5, 0, 5, 0),
            }
        }
    )
    existing = [
        StrictDevice("dev-account", {(DOMAIN, "entry-1")}),
        StrictDevice("dev-inbox", {(DOMAIN, "entry-1:mb-inbox")}),
        StrictDevice("dev-receipts", {(DOMAIN, "entry-1:mb-receipts")}),
        StrictDevice("dev-stale", {(DOMAIN, "entry-1:mb-stale")}),
    ]

    with (
        patch("custom_components.jmap.async_get_device_registry", return_value=registry),
        patch(
            "custom_components.jmap.async_entries_for_config_entry",
            return_value=existing,
        ) as mock_entries,
    ):
        await _register_devices(MagicMock(), entry, coord)

    mock_entries.assert_called_once_with(registry, "entry-1")
    assert removed == ["dev-stale"]
