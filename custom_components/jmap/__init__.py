"""The JMAP Mail integration."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import (
    DeviceEntry,
    DeviceEntryType,
    async_entries_for_config_entry,
    async_get as async_get_device_registry,
)
from homeassistant.helpers.update_coordinator import UpdateFailed

from .attachments import check_attachments
from .const import (
    ATTR_ATTACHMENTS,
    ATTR_BCC,
    ATTR_BODY,
    ATTR_CC,
    ATTR_EMAIL_ID,
    ATTR_FROM,
    ATTR_HEADERS,
    ATTR_HTML,
    ATTR_LIMIT,
    ATTR_MAILBOX_ID,
    ATTR_MAILBOX_NAME,
    ATTR_MAILBOX_ROLE,
    ATTR_QUERY,
    ATTR_REPLY_TO,
    ATTR_SUBJECT,
    ATTR_TO,
    ATTR_UNREAD_ONLY,
    CONF_FROM_NAME,
    CONF_IDENTITY_ID,
    CONF_MONITORED_MAILBOXES,
    CONF_PASSWORD,
    CONF_SERVER_URL,
    CONF_TOKEN,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
    MAX_BODY_CHARS,
    ROLE_INBOX,
    SERVICE_ARCHIVE,
    SERVICE_DELETE,
    SERVICE_FLAG,
    SERVICE_GET_EMAIL,
    SERVICE_MARK_READ,
    SERVICE_MARK_UNREAD,
    SERVICE_MOVE,
    SERVICE_SEARCH,
    SERVICE_SEND_EMAIL,
    SERVICE_UNFLAG,
)
from .coordinator import JMAPCoordinator
from .jmap_client import JMAPAuthError, JMAPClient, JMAPError, mailbox_path

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.NOTIFY]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up JMAP from a config entry."""
    if entry.data[CONF_SERVER_URL].lower().startswith("http://"):
        _LOGGER.warning(
            "The server URL of %s starts with http://, so the password or token "
            "is sent unencrypted. Use https://",
            entry.title,
        )
    http = async_get_clientsession(
        hass, verify_ssl=entry.data.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL)
    )
    client = JMAPClient(
        http,
        server_url=entry.data[CONF_SERVER_URL],
        token=entry.data.get(CONF_TOKEN),
        username=entry.data.get(CONF_USERNAME),
        password=entry.data.get(CONF_PASSWORD),
        verify_ssl=entry.data.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL),
    )
    coordinator = JMAPCoordinator(hass, entry, client)

    try:
        await coordinator.async_setup()
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryAuthFailed:
        raise
    except JMAPAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except (JMAPError, UpdateFailed) as err:
        raise ConfigEntryNotReady(str(err)) from err

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    await _register_devices(hass, entry, coordinator)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _async_register_services(hass)
    coordinator.async_start_push()

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator: JMAPCoordinator | None = hass.data.get(DOMAIN, {}).pop(
            entry.entry_id, None
        )
        if coordinator is not None:
            await coordinator.async_shutdown()
        if not hass.data.get(DOMAIN):
            for service in (
                SERVICE_SEND_EMAIL,
                SERVICE_MARK_READ,
                SERVICE_MARK_UNREAD,
                SERVICE_ARCHIVE,
                SERVICE_DELETE,
                SERVICE_MOVE,
                SERVICE_FLAG,
                SERVICE_UNFLAG,
                SERVICE_SEARCH,
                SERVICE_GET_EMAIL,
            ):
                hass.services.async_remove(DOMAIN, service)
    return unload_ok


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def _register_devices(
    hass: HomeAssistant, entry: ConfigEntry, coordinator: JMAPCoordinator
) -> None:
    """Create one HA device per JMAP mailbox so they group naturally in the UI."""
    registry = async_get_device_registry(hass)
    server_url = entry.data[CONF_SERVER_URL]
    account_device: DeviceEntry = registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        name=entry.title,
        manufacturer="JMAP",
        model="Mail account",
        configuration_url=server_url,
        entry_type=DeviceEntryType.SERVICE,
    )
    mailboxes = coordinator.data["mailboxes"]
    monitored = set(entry.options.get(CONF_MONITORED_MAILBOXES) or [])
    wanted_ids: set[str] = set()
    for mb in mailboxes.values():
        if mb.role != ROLE_INBOX and mb.id not in monitored:
            continue
        wanted_ids.add(mb.id)
        path = mailbox_path(mb, mailboxes)
        registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, f"{entry.entry_id}:{mb.id}")},
            via_device=(DOMAIN, entry.entry_id),
            name=f"{entry.title} > {path}",
            manufacturer="JMAP",
            model=f"Mailbox ({mb.role or 'folder'})",
            entry_type=DeviceEntryType.SERVICE,
        )

    # Remove devices left over from a previous setup that registered every mailbox.
    account_identifier = (DOMAIN, entry.entry_id)
    for device in async_entries_for_config_entry(registry, entry.entry_id):
        if account_identifier in device.identifiers:
            continue
        keep = False
        for domain, ident in device.identifiers:
            if domain != DOMAIN or ":" not in ident:
                continue
            _, mb_id = ident.split(":", 1)
            if mb_id in wanted_ids:
                keep = True
                break
        if not keep:
            registry.async_remove_device(device.id)


def _resolve_coordinator(hass: HomeAssistant, account: str | None) -> JMAPCoordinator:
    entries: dict[str, JMAPCoordinator] = hass.data.get(DOMAIN, {})
    if not entries:
        raise ServiceValidationError("No JMAP accounts configured")
    if not account:
        if len(entries) == 1:
            return next(iter(entries.values()))
        raise ServiceValidationError(
            "Multiple JMAP accounts configured; pass 'account' to disambiguate"
        )
    for coord in entries.values():
        if coord.entry.title == account or coord.entry.entry_id == account:
            return coord
    raise ServiceValidationError(f"No JMAP account matching '{account}'")


def _async_register_services(hass: HomeAssistant) -> None:
    """Register the integration's services; idempotent across entries."""

    def coordinator_for(call: ServiceCall) -> JMAPCoordinator:
        return _resolve_coordinator(hass, call.data.get("account"))

    async def require_reader(call: ServiceCall) -> None:
        """Automations run without a user. A person, or a script a person
        starts, has to be an administrator to search or read mail."""
        if call.context.user_id is None:
            return
        user = await hass.auth.async_get_user(call.context.user_id)
        if user is None or not user.is_admin:
            raise Unauthorized(context=call.context)

    async def send_email(call: ServiceCall) -> ServiceResponse:
        coord = coordinator_for(call)
        identities = await coord.client.list_identities()
        if not identities:
            raise HomeAssistantError("Server returned no identities")
        identity_id = (
            call.data.get(CONF_IDENTITY_ID)
            or coord.entry.options.get(CONF_IDENTITY_ID)
            or coord.entry.data.get(CONF_IDENTITY_ID)
            or identities[0]["id"]
        )
        from_addr = None
        from_name = coord.entry.options.get(CONF_FROM_NAME) or coord.entry.data.get(
            CONF_FROM_NAME
        )
        if call.data.get(ATTR_FROM) or from_name:
            ident = next((i for i in identities if i["id"] == identity_id), identities[0])
            from_addr = {
                "email": call.data.get(ATTR_FROM) or ident["email"],
                "name": from_name or ident.get("name") or "",
            }
        attachments = await asyncio.to_thread(
            check_attachments, hass, call.data.get(ATTR_ATTACHMENTS)
        )
        result = await coord.client.send_email(
            identity_id=identity_id,
            to=call.data[ATTR_TO],
            subject=call.data[ATTR_SUBJECT],
            text=call.data.get(ATTR_BODY),
            html=call.data.get(ATTR_HTML),
            cc=call.data.get(ATTR_CC),
            bcc=call.data.get(ATTR_BCC),
            reply_to=call.data.get(ATTR_REPLY_TO),
            from_address=from_addr,
            attachments=attachments,
            headers=call.data.get(ATTR_HEADERS),
        )
        return {"result": result}

    async def mark_read(call: ServiceCall) -> None:
        coord = coordinator_for(call)
        await coord.client.mark_read(call.data[ATTR_EMAIL_ID], True)
        await coord.async_request_refresh()

    async def mark_unread(call: ServiceCall) -> None:
        coord = coordinator_for(call)
        await coord.client.mark_read(call.data[ATTR_EMAIL_ID], False)
        await coord.async_request_refresh()

    async def archive(call: ServiceCall) -> None:
        coord = coordinator_for(call)
        await coord.client.archive(call.data[ATTR_EMAIL_ID])
        await coord.async_request_refresh()

    async def delete(call: ServiceCall) -> None:
        coord = coordinator_for(call)
        await coord.client.delete(call.data[ATTR_EMAIL_ID])
        await coord.async_request_refresh()

    async def move(call: ServiceCall) -> None:
        coord = coordinator_for(call)
        mb_id = call.data.get(ATTR_MAILBOX_ID)
        if mb_id is None:
            name = call.data.get(ATTR_MAILBOX_NAME)
            if name is None:
                raise ServiceValidationError(
                    "mailbox_id or mailbox_name is required"
                )
            mb = await coord.client.find_mailbox_by_name(name)
            if mb is None:
                raise ServiceValidationError(f"No mailbox named '{name}'")
            mb_id = mb.id
        await coord.client.move(call.data[ATTR_EMAIL_ID], mb_id)
        await coord.async_request_refresh()

    async def flag(call: ServiceCall) -> None:
        coord = coordinator_for(call)
        await coord.client.flag(call.data[ATTR_EMAIL_ID], True)
        await coord.async_request_refresh()

    async def unflag(call: ServiceCall) -> None:
        coord = coordinator_for(call)
        await coord.client.flag(call.data[ATTR_EMAIL_ID], False)
        await coord.async_request_refresh()

    async def search(call: ServiceCall) -> ServiceResponse:
        await require_reader(call)
        coord = coordinator_for(call)
        mailbox_id = call.data.get(ATTR_MAILBOX_ID)
        if not mailbox_id and call.data.get(ATTR_MAILBOX_ROLE):
            role = call.data[ATTR_MAILBOX_ROLE]
            mb = await coord.client.find_mailbox_by_role(role)
            if mb is None:
                raise ServiceValidationError(f"No mailbox with role '{role}'")
            mailbox_id = mb.id
        emails, total = await coord.client.query_emails_with_total(
            text=call.data.get(ATTR_QUERY),
            from_address=call.data.get(ATTR_FROM),
            mailbox_id=mailbox_id,
            unread_only=bool(call.data.get(ATTR_UNREAD_ONLY, False)),
            limit=int(call.data.get(ATTR_LIMIT, 20)),
        )
        return {
            "emails": [e.to_event_payload() for e in emails],
            "total": total,
        }

    async def get_email(call: ServiceCall) -> ServiceResponse:
        await require_reader(call)
        coord = coordinator_for(call)
        email_id = call.data[ATTR_EMAIL_ID]
        email = await coord.client.get_email_with_body(email_id, MAX_BODY_CHARS)
        if email is None:
            raise ServiceValidationError(f"No email with id '{email_id}'")
        return email

    base = {vol.Optional("account"): cv.string}

    schemas: dict[str, tuple[Any, Any, SupportsResponse]] = {
        SERVICE_SEND_EMAIL: (
            vol.Schema(
                {
                    **base,
                    vol.Required(ATTR_TO): vol.All(cv.ensure_list, [cv.string]),
                    vol.Required(ATTR_SUBJECT): cv.string,
                    vol.Optional(ATTR_BODY): cv.string,
                    vol.Optional(ATTR_HTML): cv.string,
                    vol.Optional(ATTR_CC): vol.All(cv.ensure_list, [cv.string]),
                    vol.Optional(ATTR_BCC): vol.All(cv.ensure_list, [cv.string]),
                    vol.Optional(ATTR_REPLY_TO): vol.All(cv.ensure_list, [cv.string]),
                    vol.Optional(ATTR_FROM): cv.string,
                    vol.Optional(ATTR_ATTACHMENTS): vol.All(cv.ensure_list, [cv.string]),
                    vol.Optional(ATTR_HEADERS): {cv.string: cv.string},
                    vol.Optional(CONF_IDENTITY_ID): cv.string,
                }
            ),
            send_email,
            SupportsResponse.OPTIONAL,
        ),
        SERVICE_MARK_READ: (
            vol.Schema({**base, vol.Required(ATTR_EMAIL_ID): cv.string}),
            mark_read,
            SupportsResponse.NONE,
        ),
        SERVICE_MARK_UNREAD: (
            vol.Schema({**base, vol.Required(ATTR_EMAIL_ID): cv.string}),
            mark_unread,
            SupportsResponse.NONE,
        ),
        SERVICE_ARCHIVE: (
            vol.Schema({**base, vol.Required(ATTR_EMAIL_ID): cv.string}),
            archive,
            SupportsResponse.NONE,
        ),
        SERVICE_DELETE: (
            vol.Schema({**base, vol.Required(ATTR_EMAIL_ID): cv.string}),
            delete,
            SupportsResponse.NONE,
        ),
        SERVICE_MOVE: (
            vol.Schema(
                {
                    **base,
                    vol.Required(ATTR_EMAIL_ID): cv.string,
                    vol.Optional(ATTR_MAILBOX_ID): cv.string,
                    vol.Optional(ATTR_MAILBOX_NAME): cv.string,
                }
            ),
            move,
            SupportsResponse.NONE,
        ),
        SERVICE_FLAG: (
            vol.Schema({**base, vol.Required(ATTR_EMAIL_ID): cv.string}),
            flag,
            SupportsResponse.NONE,
        ),
        SERVICE_UNFLAG: (
            vol.Schema({**base, vol.Required(ATTR_EMAIL_ID): cv.string}),
            unflag,
            SupportsResponse.NONE,
        ),
        SERVICE_SEARCH: (
            vol.Schema(
                {
                    **base,
                    vol.Optional(ATTR_QUERY): cv.string,
                    vol.Optional(ATTR_FROM): cv.string,
                    vol.Optional(ATTR_MAILBOX_ID): cv.string,
                    vol.Optional(ATTR_MAILBOX_ROLE): cv.string,
                    vol.Optional(ATTR_UNREAD_ONLY, default=False): cv.boolean,
                    vol.Optional(ATTR_LIMIT, default=20): vol.All(
                        vol.Coerce(int), vol.Range(min=1, max=200)
                    ),
                }
            ),
            search,
            SupportsResponse.ONLY,
        ),
        SERVICE_GET_EMAIL: (
            vol.Schema({**base, vol.Required(ATTR_EMAIL_ID): cv.string}),
            get_email,
            SupportsResponse.ONLY,
        ),
    }

    def _wrap_jmap_errors(handler):
        async def _wrapped(call: ServiceCall) -> Any:
            try:
                return await handler(call)
            except JMAPError as err:
                raise HomeAssistantError(str(err)) from err

        return _wrapped

    for name, (schema, handler, supports) in schemas.items():
        if hass.services.has_service(DOMAIN, name):
            continue
        hass.services.async_register(
            DOMAIN,
            name,
            _wrap_jmap_errors(handler),
            schema=schema,
            supports_response=supports,
        )
