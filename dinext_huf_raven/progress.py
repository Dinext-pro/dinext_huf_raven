"""Drive Raven's shared TypingIndicator from committed assistant requests."""

from contextlib import contextmanager
from datetime import timedelta
from functools import partial

import frappe
from frappe import _
from frappe.realtime import get_doc_room, get_user_room
from frappe.utils import now_datetime

from dinext_huf_raven.raven_context import EVENT

_CHANNEL = "Raven Channel"
_ACTIVE = ("Pending", "Running", "Ready")


def _text(phase, language):
    # The Raven room also includes colleagues without access to the agent's sources.
    # No prompts, action labels, document names, provider output or errors go here.
    options = {
        "Pending": _("Request queued…", lang=language),
        "Running": _("Processing the request…", lang=language),
        "voice": _("Recognizing speech…", lang=language),
        "documents": _("Searching documents…", lang=language),
        "records": _("Retrieving data…", lang=language),
        "answer": _("Preparing a reply…", lang=language),
        "Ready": _("Sending the reply…", lang=language),
        "multiple": _("Processing several requests…", lang=language),
    }
    return options.get(phase, options["Running"])


def _timeout():
    from dinext_huf_raven.bridge import JOB_TIMEOUT

    return JOB_TIMEOUT + 90


def _stage_key(event_id):
    return "dinext:ai:stage:" + event_id


def _live(channel):
    return frappe.get_all(
        EVENT, filters={"channel_id": channel, "status": ["in", _ACTIVE],
                        "modified": [">=", now_datetime() - timedelta(seconds=_timeout())]},
        fields=["name", "status", "raven_bot", "requester_user"],
        limit=2, order_by="creation asc, name asc",
    )


def _payload(channel, rows, viewer=None):
    if not rows:
        return "ai_event_clear", {"channel_id": channel}
    current = rows[0]
    language = frappe.db.get_value("User", viewer or current.requester_user, "language") or frappe.local.lang
    if len(rows) > 1:
        return "ai_event", {"channel_id": channel, "text": _text("multiple", language)}
    phase = current.status
    if phase == "Running":
        phase = frappe.cache.get_value(_stage_key(current.name), expires=True) or phase
    profile = frappe.db.get_value("Raven Bot", current.raven_bot, "raven_user")
    return "ai_event", {"channel_id": channel, "text": _text(phase, language), "bot": profile}


def _publish(channel, *, viewer=None, event_id=None, phase=None):
    # Workers have a task_id. An explicit room prevents Frappe from redirecting
    # these events into the private RQ progress room.
    try:
        key = frappe.cache.make_key("dinext:ai:indicator:" + channel)
        with frappe.cache.lock(key, timeout=5, blocking_timeout=1):
            # A window request or a tool can be inside an older SQL snapshot.
            # Replay only the last committed status under the same channel lock.
            state_key = "dinext:ai:room:" + channel
            if viewer or phase:
                rows = frappe.cache.get_value(state_key, expires=True)
                if rows is None:
                    return
                if phase:
                    if not any(row.name == event_id and row.status == "Running" for row in rows):
                        return
                    frappe.cache.set_value(_stage_key(event_id), phase, expires_in_sec=_timeout())
            else:
                if event_id:
                    frappe.cache.delete_value(_stage_key(event_id))
                meta = frappe.db.get_value(_CHANNEL, channel, ["is_ai_thread", "is_archived"], as_dict=True)
                if not meta or meta.is_ai_thread:
                    return
                rows = _live(channel) if not meta.is_archived and frappe.db.get_single_value(
                    "Dinext AI Settings", "enabled"
                ) else []
                frappe.cache.set_value(state_key, rows, expires_in_sec=_timeout())
            event, payload = _payload(channel, rows, viewer)
            room = get_user_room(viewer) if viewer else get_doc_room(_CHANNEL, channel)
            frappe.publish_realtime(event, payload, room=room)
    except Exception as exc:
        # Redis or a disconnected UI must never abort a send or an ERP transaction.
        frappe.logger("dinext_huf_raven").warning("Agent indicator unavailable: %s", type(exc).__name__)


def changed(event):
    """Call before enqueuing, so even a fast worker cannot race a late Pending signal."""
    if event.get("channel_id") and event.get("name"):
        frappe.db.after_commit.add(partial(_publish, event.channel_id, event_id=event.name))


def restore(channel):
    """Replay the current status to an arriving viewer, without changing other clients."""
    if frappe.has_permission(_CHANNEL, "read", doc=channel):
        _publish(channel, viewer=frappe.session.user)


def refresh_rooms():
    """Recover missed updates and clear expired indicators after a worker disconnect."""
    since = now_datetime() - timedelta(seconds=_timeout() * 2)
    try:
        channels = frappe.get_all(EVENT, filters={"modified": [">=", since]},
                                  pluck="channel_id", distinct=True, order_by="channel_id")
    except Exception as exc:
        frappe.logger("dinext_huf_raven").warning("Indicator refresh unavailable: %s", type(exc).__name__)
        return
    for channel in channels:
        _publish(channel)


def stage(event, phase):
    if event.get("status") == "Running" and event.get("channel_id"):
        _publish(event.channel_id, event_id=event.name, phase=phase)


@contextmanager
def tool(event, phase):
    stage(event, phase)
    try:
        yield
    finally:
        stage(event, "answer")
