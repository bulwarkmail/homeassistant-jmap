"""Tests for Home Assistant service handlers registered by the JMAP integration."""
from __future__ import annotations

import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.core import ServiceCall
from homeassistant.exceptions import HomeAssistantError

from custom_components.jmap import _async_register_services
from custom_components.jmap.const import (
    ATTR_EMAIL_ID,
    ATTR_MAILBOX_ID,
    DOMAIN,
    SERVICE_MOVE,
)
from custom_components.jmap.jmap_client import JMAPMethodError


def _make_service_hass(coordinators: dict[str, MagicMock]):
    registered: dict[tuple[str, str], tuple] = {}

    class FakeServices:
        def has_service(self, domain: str, name: str) -> bool:
            return (domain, name) in registered

        def async_register(
            self, domain: str, name: str, handler, schema=None, supports_response=None
        ):
            registered[(domain, name)] = (handler, schema, supports_response)

        async def call(self, domain: str, name: str, data: dict):
            handler, schema, _ = registered[(domain, name)]
            validated = schema(data) if schema is not None else data
            if "hass" in inspect.signature(ServiceCall.__init__).parameters:
                call = ServiceCall(hass, domain, name, validated)
            else:
                call = ServiceCall(domain, name, validated)
            return await handler(call)

    async def get_user(uid):
        return SimpleNamespace(is_admin=(uid == "admin"))

    hass = SimpleNamespace(
        data={DOMAIN: coordinators},
        auth=SimpleNamespace(async_get_user=get_user),
        services=FakeServices(),
        config=SimpleNamespace(
            config_dir="/tmp",
            allowlist_external_dirs=set(),
            media_dirs={},
        ),
    )
    _async_register_services(hass)
    return hass


@pytest.mark.asyncio
async def test_move_service_raises_home_assistant_error_when_server_rejects():
    coord = MagicMock()
    coord.entry = SimpleNamespace(
        entry_id="e1", title="you@example.org", data={}, options={}
    )
    coord.client = MagicMock()
    coord.client.move = AsyncMock(
        side_effect=JMAPMethodError("Email/set", "invalidProperties", "Mailbox deleted")
    )
    coord.async_request_refresh = AsyncMock()

    hass = _make_service_hass({"e1": coord})

    with pytest.raises(HomeAssistantError, match="Mailbox deleted"):
        await hass.services.call(
            DOMAIN,
            SERVICE_MOVE,
            {ATTR_EMAIL_ID: "m1", ATTR_MAILBOX_ID: "gone"},
        )
    coord.async_request_refresh.assert_not_awaited()
