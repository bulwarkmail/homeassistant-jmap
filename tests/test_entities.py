"""Tests for JMAP notify, sensor, and binary_sensor entities."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.jmap.jmap_client import JMAPError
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
