"""Private previews produced by Huf's native streaming runtime."""

import asyncio
from time import monotonic

import frappe
from redis.exceptions import RedisError

from dinext_huf_raven import bridge
from dinext_huf_raven.raven_context import EVENT, authorize_event

PREVIEW_SECONDS = 180
MAX_PREVIEW_CHARS = 60000


def _key(event):
    return f"dinext-chat-stream:{event.requester_user}:{event.name}"


def _cache_text(event, text):
    try:
        frappe.cache().set_value(_key(event), text, expires_in_sec=PREVIEW_SECONDS)
    except RedisError:
        return


async def _collect(event, params):
    from huf.ai.agent.integration import run_agent_stream

    text = ""
    last_update = 0
    async for item in run_agent_stream(**params):
        content = item.get("content")
        if item.get("type") != "delta" or not isinstance(content, str):
            continue
        text = (text + content)[:MAX_PREVIEW_CHARS]
        current_time = monotonic()
        if current_time - last_update >= 0.25:
            _cache_text(event, text)
            last_update = current_time
    if text:
        _cache_text(event, text)


def run(event, params):
    asyncio.run(_collect(event, params))


def read(event_id, user):
    event = frappe.get_doc(EVENT, event_id)
    if event.status != "Running" or event.requester_user != user:
        return None
    try:
        if not authorize_event(event).direct:
            return None
        bridge.check_disclosure(event)
        return frappe.cache().get_value(_key(event))
    except (RedisError, frappe.PermissionError, frappe.DoesNotExistError):
        return None
