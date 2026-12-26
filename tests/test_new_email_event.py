"""What the new-mail event says about where the mail is."""
from __future__ import annotations

from types import SimpleNamespace

from custom_components.jmap.coordinator import JMAPCoordinator


def test_event_names_the_folder_role():
    fired = []
    coordinator = SimpleNamespace(
        entry=SimpleNamespace(title="me", entry_id="e"),
        hass=SimpleNamespace(bus=SimpleNamespace(async_fire=lambda name, data: fired.append(data))),
        data=None,
    )
    email = SimpleNamespace(mailbox_ids=["j"], to_event_payload=lambda: {})

    JMAPCoordinator._fire_events(
        coordinator, [email], [], {"j": SimpleNamespace(name="Spam", role="junk")}
    )

    assert fired[0]["mailbox_roles"] == ["junk"]
