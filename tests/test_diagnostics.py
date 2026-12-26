"""What a diagnostics download may say about the account."""
from __future__ import annotations

from types import SimpleNamespace

from custom_components.jmap.const import DOMAIN
from custom_components.jmap.diagnostics import async_get_config_entry_diagnostics


async def test_address_and_own_folder_names_stay_out():
    boxes = {
        key: SimpleNamespace(id=key, name=name, role=role, total_emails=1, unread_emails=0)
        for key, name, role in (("a", "Inbox", "inbox"), ("b", "Divorce lawyer", None))
    }
    coordinator = SimpleNamespace(
        client=SimpleNamespace(
            session=SimpleNamespace(
                primary_account_id="acc",
                submission_account_id="acc",
                event_source_url="",
                capabilities={},
            )
        ),
        data={"mailboxes": boxes},
    )
    entry = SimpleNamespace(entry_id="e", data={}, options={}, title="me@example.org")
    hass = SimpleNamespace(data={DOMAIN: {"e": coordinator}})

    out = str(await async_get_config_entry_diagnostics(hass, entry))

    assert "me@example.org" not in out
    assert "Divorce lawyer" not in out
    assert "Inbox" in out
