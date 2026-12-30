"""Smoke test for the config flow helper functions.

Full HA config-flow tests need pytest-homeassistant-custom-component; this file
exercises the framework-agnostic helpers so basic regressions still get caught
by `pytest -q`.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.jmap.config_flow import (
    JMAPConfigFlow,
    JMAPOptionsFlow,
    _normalize_credentials,
    cv_ensure_list,
)
from custom_components.jmap.const import (
    CONF_FROM_NAME,
    CONF_IDENTITY_ID,
    CONF_MONITORED_MAILBOXES,
    CONF_PASSWORD,
    CONF_POLL_INTERVAL,
    CONF_SERVER_URL,
    CONF_TOKEN,
    CONF_USE_PUSH,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from custom_components.jmap.jmap_client import JMAPError, Mailbox


def test_normalize_credentials_token_only():
    out = _normalize_credentials(
        {CONF_SERVER_URL: "https://x", CONF_TOKEN: "abc"}
    )
    assert out[CONF_USERNAME] is None
    assert out[CONF_PASSWORD] is None
    assert out[CONF_VERIFY_SSL] is True


def test_normalize_credentials_basic():
    out = _normalize_credentials(
        {
            CONF_SERVER_URL: "https://x",
            CONF_USERNAME: "u",
            CONF_PASSWORD: "p",
            CONF_VERIFY_SSL: False,
        }
    )
    assert out[CONF_TOKEN] is None
    assert out[CONF_USERNAME] == "u"
    assert out[CONF_VERIFY_SSL] is False


def test_cv_ensure_list_passthrough():
    assert cv_ensure_list(None) == []
    assert cv_ensure_list("a") == ["a"]
    assert cv_ensure_list(["a", "b"]) == ["a", "b"]


def _make_entry(options: dict):
    return SimpleNamespace(
        entry_id="entry-1",
        title="you@example.org",
        data={
            CONF_SERVER_URL: "https://mail.example.org",
            CONF_TOKEN: "tok",
            CONF_VERIFY_SSL: False,
        },
        options=options,
    )


@pytest.mark.asyncio
async def test_options_flow_preserves_saved_mailboxes_and_identity_during_outage():
    entry = _make_entry(
        {
            CONF_POLL_INTERVAL: 60,
            CONF_USE_PUSH: True,
            CONF_FROM_NAME: "Home",
            CONF_IDENTITY_ID: "id-secondary",
            CONF_MONITORED_MAILBOXES: ["mb-receipts"],
        }
    )
    flow = JMAPOptionsFlow(entry)
    flow.hass = MagicMock()

    failing_client = MagicMock()
    failing_client.connect = AsyncMock(side_effect=JMAPError("server unreachable"))

    with (
        patch(
            "custom_components.jmap.config_flow.async_get_clientsession",
            return_value=MagicMock(),
        ) as mock_session,
        patch(
            "custom_components.jmap.config_flow.JMAPClient",
            return_value=failing_client,
        ),
    ):
        form = await flow.async_step_init()
        assert form["type"] == "form"
        mock_session.assert_called_once_with(flow.hass, verify_ssl=False)

        result = await flow.async_step_init(
            {
                CONF_POLL_INTERVAL: 120,
                CONF_USE_PUSH: False,
                CONF_FROM_NAME: "Home",
            }
        )

    assert result["type"] == "create_entry"
    assert result["data"][CONF_POLL_INTERVAL] == 120
    assert result["data"][CONF_USE_PUSH] is False
    assert result["data"][CONF_IDENTITY_ID] == "id-secondary"
    assert result["data"][CONF_MONITORED_MAILBOXES] == ["mb-receipts"]


@pytest.mark.asyncio
async def test_options_flow_schema_serializes_for_home_assistant_ui():
    from homeassistant.helpers import config_validation as cv

    entry = _make_entry(
        {
            CONF_POLL_INTERVAL: 60,
            CONF_USE_PUSH: True,
            CONF_FROM_NAME: "Home",
            CONF_IDENTITY_ID: "id-primary",
            CONF_MONITORED_MAILBOXES: ["mb-receipts"],
        }
    )
    flow = JMAPOptionsFlow(entry)
    flow.hass = MagicMock()

    client = MagicMock()
    client.connect = AsyncMock()
    client.list_mailboxes = AsyncMock(
        return_value={
            "mb-inbox": Mailbox("mb-inbox", "Inbox", "inbox", None, 1, 1, 1, 1),
            "mb-receipts": Mailbox("mb-receipts", "Receipts", None, None, 2, 0, 2, 0),
        }
    )
    client.list_identities = AsyncMock(
        return_value=[
            {"id": "id-primary", "name": "Primary", "email": "primary@example.org"},
        ]
    )

    with (
        patch(
            "custom_components.jmap.config_flow.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch("custom_components.jmap.config_flow.JMAPClient", return_value=client),
    ):
        form = await flow.async_step_init()

    try:
        import probatio

        serialized = probatio.to_field_list(
            form["data_schema"], custom_serializer=cv.custom_serializer
        )
    except ImportError:
        import voluptuous_serialize

        serialized = voluptuous_serialize.convert(
            form["data_schema"], custom_serializer=cv.custom_serializer
        )
    mb_field = next(f for f in serialized if f["name"] == CONF_MONITORED_MAILBOXES)
    assert mb_field["type"] == "multi_select"
    assert mb_field["default"] == ["mb-receipts"]
    validated = form["data_schema"](
        {
            CONF_POLL_INTERVAL: 60,
            CONF_USE_PUSH: True,
            CONF_FROM_NAME: "Home",
            CONF_IDENTITY_ID: "id-primary",
            CONF_MONITORED_MAILBOXES: ["mb-receipts"],
        }
    )
    assert validated[CONF_MONITORED_MAILBOXES] == ["mb-receipts"]


@pytest.mark.asyncio
async def test_reauth_with_new_password_clears_expired_token(
    fake_jmap_server, http_session
):
    entry = SimpleNamespace(
        entry_id="entry-reauth",
        title="you@example.com",
        data={
            CONF_SERVER_URL: str(fake_jmap_server.make_url("")),
            CONF_TOKEN: "expired-token",
            CONF_USERNAME: "you",
            CONF_PASSWORD: "old-password",
            CONF_VERIFY_SSL: True,
        },
        options={},
    )
    flow = JMAPConfigFlow()
    flow.context = {"entry_id": entry.entry_id}
    flow.hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_get_entry=lambda eid: entry if eid == entry.entry_id else None,
            async_update_entry=MagicMock(),
            async_reload=AsyncMock(),
        )
    )

    with patch(
        "custom_components.jmap.config_flow.async_get_clientsession",
        return_value=http_session,
    ):
        form = await flow.async_step_reauth(entry.data)
        assert form["type"] == "form"

        result = await flow.async_step_reauth_confirm({CONF_PASSWORD: "secret"})

    assert result["type"] == "abort"
    assert result["reason"] == "reauth_successful"
    updated_data = flow.hass.config_entries.async_update_entry.call_args.kwargs["data"]
    assert updated_data[CONF_TOKEN] is None
    assert updated_data[CONF_PASSWORD] == "secret"


def test_translation_placeholders_match_strings():
    import json
    import re
    from pathlib import Path

    base = Path(__file__).resolve().parent.parent / "custom_components" / "jmap"
    strings = json.loads((base / "strings.json").read_text(encoding="utf-8"))
    en = json.loads((base / "translations" / "en.json").read_text(encoding="utf-8"))

    placeholder_re = re.compile(r"\{([a-zA-Z0-9_]+)\}")

    def walk(s_node, t_node, path=""):
        assert type(s_node) is type(t_node), f"type mismatch at {path}"
        if isinstance(s_node, dict):
            assert set(s_node.keys()) == set(t_node.keys()), f"key mismatch at {path}"
            for k in s_node:
                walk(s_node[k], t_node[k], f"{path}.{k}" if path else k)
        elif isinstance(s_node, str):
            assert set(placeholder_re.findall(s_node)) == set(
                placeholder_re.findall(t_node)
            ), f"placeholder mismatch at {path}: {s_node!r} vs {t_node!r}"

    walk(strings, en)
