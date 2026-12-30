"""Who may search and read mail through the services."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from homeassistant.exceptions import Unauthorized

from custom_components import jmap


async def _call(service, user_id):
    handlers = {}

    async def read(email_id, max_chars):
        return {"text": "body"}

    async def get_user(wanted):
        return SimpleNamespace(is_admin=wanted == "admin")

    async def query(**kwargs):
        return [], 0

    coordinator = SimpleNamespace(
        client=SimpleNamespace(get_email_with_body=read, query_emails_with_total=query)
    )
    hass = SimpleNamespace(
        data={jmap.DOMAIN: {"entry": coordinator}},
        auth=SimpleNamespace(async_get_user=get_user),
        services=SimpleNamespace(
            has_service=lambda domain, name: False,
            async_register=lambda domain, name, handler, **kw: handlers.update({name: handler}),
        ),
    )
    jmap._async_register_services(hass)
    call = SimpleNamespace(data={"email_id": "e1"}, context=SimpleNamespace(user_id=user_id))
    return await handlers[service](call)


@pytest.mark.parametrize("user_id", [None, "admin"])
async def test_automations_and_admins_read(user_id):
    assert await _call(jmap.SERVICE_GET_EMAIL, user_id) == {"text": "body"}
    assert await _call(jmap.SERVICE_SEARCH, user_id) == {"emails": [], "total": 0}


@pytest.mark.parametrize("service", [jmap.SERVICE_GET_EMAIL, jmap.SERVICE_SEARCH])
async def test_other_users_are_refused(service):
    with pytest.raises(Unauthorized):
        await _call(service, "guest")
