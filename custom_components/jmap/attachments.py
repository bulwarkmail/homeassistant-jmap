"""Which files may be sent as a mail attachment."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from .const import MAX_ATTACHMENT_BYTES


def _problem(hass: HomeAssistant, path: str) -> str | None:
    """Why the file can't be attached, or None. Links and `..` are resolved first."""
    real = Path(os.path.realpath(path))
    allowed = (*hass.config.allowlist_external_dirs, *hass.config.media_dirs.values())
    if not path or not any(
        real.is_relative_to(os.path.realpath(folder)) for folder in allowed
    ):
        return (
            "is not in a folder Home Assistant may read from. Put it in the www "
            "folder of your config or in a media folder, or add its folder to "
            "allowlist_external_dirs under homeassistant: in configuration.yaml"
        )
    config = Path(os.path.realpath(hass.config.config_dir))
    if real.is_relative_to(config) and (
        real.name == "secrets.yaml" or ".storage" in real.relative_to(config).parts
    ):
        return "holds Home Assistant's secrets and is never attached"
    if not real.is_file():
        return "is not a file"
    if real.stat().st_size > MAX_ATTACHMENT_BYTES:
        return f"is larger than {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB"
    return None


def check_attachments(hass: HomeAssistant, attachments: Any) -> list[str]:
    """Return the attachment paths, or refuse the whole message."""
    if not attachments:
        return []
    if isinstance(attachments, (str, os.PathLike)):
        attachments = [attachments]
    paths = [os.fspath(item) for item in attachments]
    for path in paths:
        if problem := _problem(hass, path):
            raise ServiceValidationError(f"Attachment '{path}' {problem}")
    return paths
