"""Shared pytest fixtures.

These tests run against the JMAP client in isolation — they do not need
pytest-homeassistant-custom-component. For full HA integration tests install
that package and follow Home Assistant's testing guide.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

import aiohttp
import pytest
from aiohttp import web


@pytest.fixture
def event_loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


_BODY_PROPERTIES = ("textBody", "htmlBody", "bodyValues")


def _email_for_get(email: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """An email as Email/get returns it: body properties only when asked for,
    body values only for the fetch flags given, cut at maxBodyValueBytes."""
    properties = args.get("properties") or []
    out = {k: v for k, v in email.items() if k not in _BODY_PROPERTIES}
    for key in ("textBody", "htmlBody"):
        if key in properties:
            out[key] = email.get(key) or []
    if "bodyValues" not in properties:
        return out
    wanted: set[str] = set()
    if args.get("fetchTextBodyValues"):
        wanted.update(p["partId"] for p in email.get("textBody") or [])
    if args.get("fetchHTMLBodyValues"):
        wanted.update(p["partId"] for p in email.get("htmlBody") or [])
    limit = args.get("maxBodyValueBytes") or 0
    values: dict[str, Any] = {}
    for part_id, value in (email.get("bodyValues") or {}).items():
        if part_id not in wanted:
            continue
        raw = value.encode()
        cut = bool(limit) and len(raw) > limit
        if cut:
            raw = raw[:limit]
        values[part_id] = {
            "value": raw.decode(errors="ignore"),
            "isTruncated": cut,
            "isEncodingProblem": False,
        }
    out["bodyValues"] = values
    return out


@pytest.fixture
async def fake_jmap_server(aiohttp_server):
    """A tiny in-process JMAP server that satisfies our client."""

    state = {
        "emails": {
            "e1": {
                "id": "e1",
                "blobId": "b1",
                "threadId": "t1",
                "mailboxIds": {"inbox": True},
                "keywords": {},
                "from": [{"email": "alice@example.com", "name": "Alice"}],
                "to": [{"email": "you@example.com"}],
                "cc": [],
                "subject": "Hello",
                "receivedAt": "2026-01-01T00:00:00Z",
                "sentAt": "2026-01-01T00:00:00Z",
                "size": 1024,
                "preview": "Hi there",
                "hasAttachment": False,
                "messageId": ["<m1@example.com>"],
            }
        },
        "email_state": "s0",
        "mailboxes": {
            "inbox": {
                "id": "inbox",
                "name": "Inbox",
                "role": "inbox",
                "parentId": None,
                "totalEmails": 1,
                "unreadEmails": 1,
                "totalThreads": 1,
                "unreadThreads": 1,
                "sortOrder": 0,
            },
            "drafts": {
                "id": "drafts",
                "name": "Drafts",
                "role": "drafts",
                "parentId": None,
                "totalEmails": 0,
                "unreadEmails": 0,
                "totalThreads": 0,
                "unreadThreads": 0,
                "sortOrder": 1,
            },
            "sent": {
                "id": "sent",
                "name": "Sent",
                "role": "sent",
                "parentId": None,
                "totalEmails": 0,
                "unreadEmails": 0,
                "totalThreads": 0,
                "unreadThreads": 0,
                "sortOrder": 2,
            },
            "archive": {
                "id": "archive",
                "name": "Archive",
                "role": "archive",
                "parentId": None,
                "totalEmails": 0,
                "unreadEmails": 0,
                "totalThreads": 0,
                "unreadThreads": 0,
                "sortOrder": 3,
            },
        },
        "identities": [
            {"id": "id1", "name": "You", "email": "you@example.com"},
        ],
    }

    async def session_handler(request: web.Request) -> web.Response:
        if request.headers.get("Authorization") not in (
            "Bearer test-token",
            "Basic eW91OnNlY3JldA==",
        ):
            return web.Response(status=401)
        base = str(request.url.with_path(""))
        return web.json_response(
            {
                "username": "you@example.com",
                "apiUrl": f"{base}/jmap",
                "downloadUrl": f"{base}/dl/{{blobId}}",
                "uploadUrl": f"{base}/upload/{{accountId}}",
                "eventSourceUrl": f"{base}/sse",
                "primaryAccounts": {
                    "urn:ietf:params:jmap:mail": "acct1",
                    "urn:ietf:params:jmap:submission": "acct1",
                },
                "accounts": {
                    "acct1": {
                        "name": "you@example.com",
                        "accountCapabilities": {
                            "urn:ietf:params:jmap:mail": {},
                        },
                    }
                },
                "capabilities": {
                    "urn:ietf:params:jmap:core": {},
                    "urn:ietf:params:jmap:mail": {},
                    "urn:ietf:params:jmap:submission": {},
                },
            }
        )

    async def api_handler(request: web.Request) -> web.Response:
        body = await request.json()
        method_responses: list[Any] = []
        for call in body.get("methodCalls", []):
            method, args, rid = call
            if method == "Mailbox/get":
                method_responses.append(
                    [
                        "Mailbox/get",
                        {
                            "accountId": "acct1",
                            "state": "m0",
                            "list": list(state["mailboxes"].values()),
                        },
                        rid,
                    ]
                )
            elif method == "Identity/get":
                method_responses.append(
                    [
                        "Identity/get",
                        {"accountId": "acct1", "list": state["identities"]},
                        rid,
                    ]
                )
            elif method == "Email/query":
                flt = args.get("filter") or {}
                matched: list[str] = []
                for eid, email in state["emails"].items():
                    if "inMailbox" in flt and not (email.get("mailboxIds") or {}).get(
                        flt["inMailbox"]
                    ):
                        continue
                    if "notKeyword" in flt and (email.get("keywords") or {}).get(
                        flt["notKeyword"]
                    ):
                        continue
                    if "from" in flt:
                        needle = flt["from"].lower()
                        if not any(
                            needle in (a.get("email") or "").lower()
                            for a in (email.get("from") or [])
                        ):
                            continue
                    if "text" in flt:
                        needle = flt["text"].lower()
                        haystack = (
                            (email.get("subject") or "")
                            + " "
                            + (email.get("preview") or "")
                        ).lower()
                        if needle not in haystack:
                            continue
                    matched.append(eid)
                limit = args.get("limit")
                sliced = matched[:limit] if isinstance(limit, int) else matched
                resp_body: dict[str, Any] = {
                    "accountId": "acct1",
                    "queryState": "q0",
                    "ids": sliced,
                }
                if args.get("calculateTotal"):
                    resp_body["total"] = len(matched)
                method_responses.append(["Email/query", resp_body, rid])
            elif method == "Email/get":
                if "#ids" in args:
                    ref = args["#ids"]
                    prev = next(
                        (r for r in method_responses if r[2] == ref["resultOf"]),
                        None,
                    )
                    ids = list((prev[1] or {}).get("ids") or []) if prev else []
                else:
                    ids = args.get("ids")
                    if ids is None:
                        ids = list(state["emails"].keys())
                method_responses.append(
                    [
                        "Email/get",
                        {
                            "accountId": "acct1",
                            "state": state["email_state"],
                            "list": [
                                _email_for_get(state["emails"][i], args)
                                for i in ids
                                if i in state["emails"]
                            ],
                            "notFound": [
                                i for i in ids if i not in state["emails"]
                            ],
                        },
                        rid,
                    ]
                )
            elif method == "Email/set":
                updated: dict[str, Any] = {}
                not_updated: dict[str, Any] = {}
                for eid, patch in (args.get("update") or {}).items():
                    email = state["emails"].get(eid)
                    if email is None:
                        not_updated[eid] = {
                            "type": "notFound",
                            "description": f"Email {eid} not found",
                        }
                        continue
                    mb_patch = patch.get("mailboxIds")
                    if isinstance(mb_patch, dict) and any(
                        mb_id not in state["mailboxes"] for mb_id in mb_patch
                    ):
                        not_updated[eid] = {
                            "type": "invalidProperties",
                            "description": "Target mailbox does not exist",
                        }
                        continue
                    for key, value in patch.items():
                        if key.startswith("keywords/"):
                            kw = key.split("/", 1)[1]
                            if value is None:
                                email["keywords"].pop(kw, None)
                            else:
                                email["keywords"][kw] = True
                        elif key == "mailboxIds":
                            email["mailboxIds"] = value
                    updated[eid] = None
                created: dict[str, Any] = {}
                not_created: dict[str, Any] = {}
                for create_id, draft in (args.get("create") or {}).items():
                    if state.get("fail_email_create"):
                        not_created[create_id] = state["fail_email_create"]
                        continue
                    new_id = f"e{len(state['emails'])+1}"
                    draft["id"] = new_id
                    draft.setdefault("blobId", f"b{new_id}")
                    draft.setdefault("threadId", f"t{new_id}")
                    state["emails"][new_id] = draft
                    created[create_id] = {"id": new_id, "blobId": draft["blobId"]}
                destroyed: list[str] = []
                not_destroyed: dict[str, Any] = {}
                for eid in args.get("destroy") or []:
                    if eid not in state["emails"]:
                        not_destroyed[eid] = {
                            "type": "notFound",
                            "description": f"Email {eid} not found",
                        }
                        continue
                    state["emails"].pop(eid, None)
                    destroyed.append(eid)
                method_responses.append(
                    [
                        "Email/set",
                        {
                            "accountId": "acct1",
                            "oldState": state["email_state"],
                            "newState": "s1",
                            "created": created,
                            "notCreated": not_created or None,
                            "updated": updated,
                            "notUpdated": not_updated or None,
                            "destroyed": destroyed,
                            "notDestroyed": not_destroyed or None,
                        },
                        rid,
                    ]
                )
                state["email_state"] = "s1"
            elif method == "EmailSubmission/set":
                created: dict[str, Any] = {}
                for create_id, _ in (args.get("create") or {}).items():
                    created[create_id] = {"id": f"sub-{create_id}"}
                method_responses.append(
                    [
                        "EmailSubmission/set",
                        {"accountId": "acct1", "created": created},
                        rid,
                    ]
                )
            elif method == "Email/changes":
                method_responses.append(
                    [
                        "Email/changes",
                        {
                            "accountId": "acct1",
                            "oldState": args["sinceState"],
                            "newState": state["email_state"],
                            "created": [],
                            "updated": [],
                            "destroyed": [],
                            "hasMoreChanges": False,
                        },
                        rid,
                    ]
                )
            else:
                method_responses.append(
                    [
                        "error",
                        {"type": "unknownMethod", "description": method},
                        rid,
                    ]
                )
        return web.json_response(
            {"methodResponses": method_responses, "sessionState": "z0"}
        )

    async def upload_handler(request: web.Request) -> web.Response:
        body = await request.read()
        return web.json_response(
            {
                "accountId": "acct1",
                "blobId": f"blob-{len(body)}",
                "type": request.headers.get("Content-Type", "application/octet-stream"),
                "size": len(body),
            }
        )

    app = web.Application()
    app.router.add_get("/.well-known/jmap", session_handler)
    app.router.add_post("/jmap", api_handler)
    app.router.add_post("/upload/{accountId}", upload_handler)
    server = await aiohttp_server(app)
    server.state = state  # expose for assertions
    return server


@pytest.fixture
async def http_session():
    async with aiohttp.ClientSession() as session:
        yield session
