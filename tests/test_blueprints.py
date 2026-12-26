"""Which senders the Ring blueprint acts on."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import jinja2
import pytest
import yaml

BLUEPRINTS = Path(__file__).parent.parent / "blueprints" / "automation" / "jmap"


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_constructor("!input", lambda loader, node: node.value)


def _ring(wanted, sender):
    blueprint = yaml.load((BLUEPRINTS / "ring_email_lights.yaml").read_text(), Loader=_Loader)
    template = jinja2.Environment().from_string(blueprint["condition"][0]["value_template"])
    trigger = SimpleNamespace(event=SimpleNamespace(data={"from": [sender], "subject": "Motion"}))
    out = template.render(trigger=trigger, sender_substring=wanted, subject_contains="motion")
    return out.strip() == "True"


@pytest.mark.parametrize(
    ("wanted", "sender"),
    [
        ("ring.com", "no-reply@ring.com"),
        ("@ring.com", "no-reply@ring.com"),
        ("ring.com", "a@mail.ring.com"),
        ("alerts@gmail.com", "Alerts@gmail.com"),
    ],
)
def test_matches(wanted, sender):
    assert _ring(wanted, sender)


@pytest.mark.parametrize(
    ("wanted", "sender"),
    [
        ("ring.com", "ring.com@evil.example"),
        ("ring.com", "a@notring.com"),
        ("alerts@gmail.com", "evil.alerts@gmail.com"),
        ("alerts@gmail.com", "evil@alerts@gmail.com"),
    ],
)
def test_does_not_match(wanted, sender):
    assert not _ring(wanted, sender)
