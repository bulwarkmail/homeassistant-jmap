"""Which files jmap.send_email and the notify platform may attach."""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from homeassistant.exceptions import ServiceValidationError

from custom_components.jmap import attachments as module
from custom_components.jmap.notify import JMAPNotifyEntity


@pytest.fixture
def hass(tmp_path):
    config = tmp_path / "config"
    for name in ("config/www", "config/.storage", "media", "other"):
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    for name in (
        "config/www/cam.jpg",
        "config/secrets.yaml",
        "config/.storage/auth",
        "media/clip.mp4",
        "other/file.txt",
    ):
        (tmp_path / name).write_text("x")
    os.symlink(config / "secrets.yaml", config / "www" / "link.yaml")
    return SimpleNamespace(
        config=SimpleNamespace(
            config_dir=str(config),
            allowlist_external_dirs={str(config / "www")},
            media_dirs={"local": str(tmp_path / "media")},
        )
    )


@pytest.mark.parametrize("name", ["config/www/cam.jpg", "media/clip.mp4"])
def test_allowed(hass, tmp_path, name):
    path = str(tmp_path / name)
    assert module.check_attachments(hass, path) == [path]


@pytest.mark.parametrize(
    "name",
    [
        "config/secrets.yaml",
        "config/.storage/auth",
        "config/www/link.yaml",
        "config/www/../secrets.yaml",
        "other/file.txt",
        "config/www",
        "config/www/missing.jpg",
    ],
)
def test_refused(hass, tmp_path, name):
    with pytest.raises(ServiceValidationError):
        module.check_attachments(hass, [f"{tmp_path}/{name}"])


def test_secrets_stay_refused_when_the_whole_config_is_allowed(hass):
    hass.config.allowlist_external_dirs = {hass.config.config_dir}
    for name in ("secrets.yaml", ".storage/auth"):
        with pytest.raises(ServiceValidationError, match="never attached"):
            module.check_attachments(hass, [f"{hass.config.config_dir}/{name}"])


def test_too_large(hass, tmp_path, monkeypatch):
    monkeypatch.setattr(module, "MAX_ATTACHMENT_BYTES", 0)
    with pytest.raises(ServiceValidationError, match="larger"):
        module.check_attachments(hass, [str(tmp_path / "media/clip.mp4")])


async def test_notify_refuses_before_talking_to_the_server(hass, tmp_path):
    entity = JMAPNotifyEntity.__new__(JMAPNotifyEntity)
    entity._coordinator = SimpleNamespace(hass=hass)
    with pytest.raises(ServiceValidationError):
        await entity.async_send_message(
            "hi",
            data={"to": "a@example.org", "attachments": [str(tmp_path / "other/file.txt")]},
        )
