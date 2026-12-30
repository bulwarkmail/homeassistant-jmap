"""Tests for Home Assistant service handlers registered by the JMAP integration."""
from __future__ import annotations

import inspect
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from homeassistant.core import ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.jmap import _async_register_services
from custom_components.jmap.const import (
    ATTR_EMAIL_ID,
    ATTR_LIMIT,
    ATTR_MAILBOX_ID,
    DOMAIN,
    SERVICE_MOVE,
    SERVICE_SEARCH,
)
from custom_components.jmap.jmap_client import JMAPClient, JMAPMethodError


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


def _email_dict(eid: str, mailbox: str, seen: bool, subject: str) -> dict:
    return {
        "id": eid,
        "blobId": f"b-{eid}",
        "threadId": f"t-{eid}",
        "mailboxIds": {mailbox: True},
        "keywords": {"$seen": True} if seen else {},
        "from": [{"email": "alice@example.org", "name": "Alice"}],
        "to": [{"email": "you@example.org"}],
        "cc": [],
        "subject": subject,
        "receivedAt": "2026-01-01T00:00:00Z",
        "sentAt": "2026-01-01T00:00:00Z",
        "size": 100,
        "preview": "Body preview",
        "hasAttachment": False,
        "messageId": [f"<{eid}@example.org>"],
    }


@pytest.mark.asyncio
async def test_search_supports_unread_only_mailbox_role_total_and_multi_account(
    fake_jmap_server, http_session
):
    fake_jmap_server.state["emails"] = {
        "e1": _email_dict("e1", "inbox", False, "Unread 1"),
        "e2": _email_dict("e2", "inbox", False, "Unread 2"),
        "e3": _email_dict("e3", "inbox", False, "Unread 3"),
        "e4": _email_dict("e4", "inbox", True, "Already read"),
        "e5": _email_dict("e5", "archive", False, "Archived unread"),
    }
    client = JMAPClient(
        http_session,
        server_url=str(fake_jmap_server.make_url("")),
        token="test-token",
    )
    await client.connect()

    coord1 = MagicMock()
    coord1.entry = SimpleNamespace(
        entry_id="a1", title="work@example.org", data={}, options={}
    )
    coord1.client = client

    coord2 = MagicMock()
    coord2.entry = SimpleNamespace(
        entry_id="a2", title="home@example.org", data={}, options={}
    )
    coord2.client = client

    hass = _make_service_hass({"a1": coord1, "a2": coord2})
    res = await hass.services.call(
        DOMAIN,
        SERVICE_SEARCH,
        {
            "account": "work@example.org",
            "mailbox_role": "inbox",
            "unread_only": True,
            ATTR_LIMIT: 2,
        },
    )
    assert len(res["emails"]) == 2
    assert res["total"] == 3
    assert all(e["is_unread"] for e in res["emails"])
    assert all("inbox" in e["mailbox_ids"] for e in res["emails"])

    with pytest.raises(ServiceValidationError, match="Multiple JMAP accounts"):
        await hass.services.call(
            DOMAIN,
            SERVICE_SEARCH,
            {"account": "", "mailbox_role": "inbox", "unread_only": True},
        )

    hass_single = _make_service_hass({"a1": coord1})
    single_res = await hass_single.services.call(
        DOMAIN,
        SERVICE_SEARCH,
        {"account": "", "mailbox_role": "inbox", "unread_only": True, ATTR_LIMIT: 2},
    )
    assert single_res["total"] == 3


def test_daily_inbox_summary_blueprint_uses_unread_filter_total_and_account():
    bp_path = (
        Path(__file__).resolve().parent.parent
        / "blueprints"
        / "automation"
        / "jmap"
        / "daily_inbox_summary.yaml"
    )
    loader = yaml.SafeLoader
    loader.add_constructor("!input", lambda l, node: f"!input:{l.construct_scalar(node)}")
    doc = yaml.load(bp_path.read_text(encoding="utf-8"), Loader=loader)

    assert "stranger" in doc["blueprint"]["description"]
    assert "account" in doc["blueprint"]["input"]
    search_step = doc["action"][0]
    assert search_step["service"] == "jmap.search"
    data = search_step["data"]
    assert "query" not in data or data.get("query") != "is:unread"
    assert data.get("unread_only") is True
    assert data.get("mailbox_role") == "inbox"
    assert "account" in data
    vars_step = doc["action"][1]["variables"]
    assert "result.total" in vars_step["count"]


def test_package_delivery_blueprint_matches_case_insensitively_and_skips_junk():
    from jinja2 import Environment

    bp_path = (
        Path(__file__).resolve().parent.parent
        / "blueprints"
        / "automation"
        / "jmap"
        / "package_delivery_alert.yaml"
    )
    loader = yaml.SafeLoader
    loader.add_constructor("!input", lambda l, node: f"!input:{l.construct_scalar(node)}")
    doc = yaml.load(bp_path.read_text(encoding="utf-8"), Loader=loader)
    tmpl = Environment().from_string(doc["condition"][0]["value_template"])

    rendered_kw = tmpl.render(
        senders=["Tracking@DHL"],
        kws=["Delivered", "Out For Delivery"],
        trigger={
            "event": {
                "data": {
                    "from": ["noreply@shop.example.org"],
                    "subject": "Your parcel was DELIVERED today",
                    "mailbox_roles": ["inbox"],
                }
            }
        },
    ).strip()
    assert rendered_kw == "True"

    rendered_sender = tmpl.render(
        senders=["Tracking@DHL"],
        kws=["unrelated"],
        trigger={
            "event": {
                "data": {
                    "from": ["tracking@dhl.example.org"],
                    "subject": "Shipment update",
                    "mailbox_roles": ["inbox"],
                }
            }
        },
    ).strip()
    assert rendered_sender == "True"

    rendered_junk = tmpl.render(
        senders=["Tracking@DHL"],
        kws=["Delivered"],
        trigger={
            "event": {
                "data": {
                    "from": ["tracking@dhl.example.org"],
                    "subject": "DELIVERED",
                    "mailbox_roles": ["junk"],
                }
            }
        },
    ).strip()
    assert rendered_junk == "False"
