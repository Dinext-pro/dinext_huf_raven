"""Deliver a committed assistant event to the originating Raven conversation."""

import re
from html import escape
from urllib.parse import unquote, urlsplit

import frappe
from frappe import _

from dinext_huf_raven import bridge, progress
from dinext_huf_raven.raven_context import EVENT, authorize_event, check_channel


_MARKDOWN_LINK = re.compile(r"\[([^\]\n]{1,250})\]\((/app/[^\s()<>]+)\)")


def _desk_link(url):
    path = unquote(urlsplit(url).path)
    return (path.startswith("/app/") and "\\" not in path
            and not any(part in {".", ".."} for part in path.split("/"))
            and not any(ord(char) < 32 for char in url))


def response_html(response, files):
    """Escape model content; make local Desk links and checked output Files clickable."""
    text = response or ""
    parts = []
    start = 0
    for match in _MARKDOWN_LINK.finditer(text):
        if not _desk_link(match[2]):
            continue
        parts.extend((escape(text[start:match.start()]),
                      f'<a href="{escape(match[2], quote=True)}">{escape(match[1])}</a>'))
        start = match.end()
    parts.append(escape(text[start:]))
    body = "<p>" + "".join(parts).replace("\n", "<br>") + "</p>"
    for doc in files:
        body += f'<p><a href="{escape(doc.file_url, quote=True)}">{escape(doc.file_name)}</a></p>'
    return body


def _protected(event):
    """A later turn can reuse protected information from the employee's Huf history."""
    import json

    def has_private_inputs(turn):
        checks = json.loads(turn.access_checks or "{}")
        return bool(checks.get("requester_only") or checks.get("reads")
                    or checks.get("artifacts") or checks.get("linked_document")
                    or json.loads(turn.source_parts or "[]") or (checks.get("source") and "linked_document" not in checks))

    if has_private_inputs(event):
        return True
    if not event.huf_conversation:
        return False
    earlier = frappe.get_all(EVENT, filters={"huf_conversation": event.huf_conversation, "creation": ["<=", event.creation]},
                             fields=["source_parts", "access_checks"], limit=bridge.MAX_HISTORY_EVENTS + 2)
    return len(earlier) > bridge.MAX_HISTORY_EVENTS or any(has_private_inputs(turn) for turn in earlier)


def publish(event, route, files):
    """Publish one message at the source. Only a neutral placeholder enters shared Raven storage for cards."""
    statuses = {"Failed": _("The assistant could not complete this request."),
                "Uncertain": _("The request needs review before it can be repeated.")}
    protected = event.status not in statuses and (bool(files) or _protected(event))
    event.delivery_mode = "Card" if protected else "Text"
    text = _("Assistant response") if protected else statuses.get(event.status, event.response)
    return route.bot.send_message(route.channel.name, text=response_html(text, [])), None


def lock_destination(event, route):
    # Disclosure replay may take time. Lock the latest member/channel rows before publishing.
    for name in dict.fromkeys((route.root_channel, route.channel.name)):
        channel = frappe.get_doc("Raven Channel", name, for_update=True)
        check_channel(channel, event.requester_user, route.bot.raven_user, for_update=True)


def deliver_event(event_name):
    """RQ entry point. A failed send rolls back messages and leaves the stored result for retry."""
    try:
        event = frappe.get_doc(EVENT, event_name, for_update=True)
    except frappe.DoesNotExistError:
        return
    statuses = {"Ready", "Failed", "Uncertain"}
    if event.status not in statuses or event.reply_message:
        return
    try:
        with bridge.employee_context(event.requester_user):
            route = authorize_event(event)
            files = bridge.check_disclosure(event) if event.status == "Ready" else []
            lock_destination(event, route)
            reply, notice = publish(event, route, files)
            progress.changed(event)
            frappe.db.set_value(EVENT, event.name, {
                "reply_message": reply, "status_message": notice, "delivery_mode": event.delivery_mode,
                "status": "Delivered" if event.status == "Ready" else event.status,
            })
    except (frappe.PermissionError, frappe.DoesNotExistError):
        # Roll back any partial Raven send or thread before withholding the result.
        frappe.db.rollback()
        current = frappe.get_doc(EVENT, event.name, for_update=True)
        if current.status in statuses and not current.reply_message:
            progress.changed(current)
            frappe.db.set_value(EVENT, current.name, {"status": "Denied", "response": None})
