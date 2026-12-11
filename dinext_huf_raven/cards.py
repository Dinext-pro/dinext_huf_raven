"""Resolve one protected Raven receipt for the authenticated reader."""

import json
from urllib.parse import urlencode

import frappe
from frappe import _
from frappe.model import table_fields
from frappe.utils import get_datetime, now_datetime

from dinext_huf_raven import actions, analytics, bridge, business, dms_cards, dms_scope
from dinext_huf_raven.business_fields import STANDARD, checked_doc, fingerprint, visible_fields
from dinext_huf_raven.raven_context import EVENT, authorize_event, denied


READ_ERRORS = (frappe.DoesNotExistError, frappe.PermissionError, frappe.ValidationError)


def bound_event(message_id):
    if not isinstance(message_id, str) or not message_id or len(message_id) > 140:
        denied()
    if frappe.session.user in (None, "Guest", "Administrator"):
        denied()
    message = frappe.get_doc("Raven Message", message_id)
    message.check_permission("read")
    if not message.is_bot_message or message.is_forwarded:
        return None
    name = frappe.db.get_value(EVENT, {"reply_message": message.name, "delivery_mode": "Card"}, "name")
    if not name:
        return None
    event = frappe.get_doc(EVENT, name)
    bot_user = frappe.db.get_value("Raven Bot", event.raven_bot, "raven_user")
    if not bot_user or message.bot != bot_user or message.channel_id != event.channel_id:
        denied()
    if not frappe.db.exists("Raven User", {"user": frappe.session.user, "enabled": 1, "type": "User"}):
        denied()
    return event


def _can_read_source(turn):
    # Re-evaluate the original event under the identity that produced it, then every source under the viewer.
    with bridge.employee_context(turn.requester_user):
        route = authorize_event(turn)
        if json.loads(turn.access_checks or "{}").get("fork"):
            bridge._check_reads(turn)
    for channel_name in {route.root_channel, route.channel.name}:
        channel = frappe.get_doc("Raven Channel", channel_name)
        channel.check_permission("read")
        if channel.is_archived:
            denied()
    for message in (route.message, *route.context_messages):
        message.check_permission("read")
        if message.link_doctype and message.link_document:
            frappe.get_doc(message.link_doctype, message.link_document).check_permission("read")
    for file in route.files:
        frappe.get_doc("File", file["file_id"]).check_permission("read")


def _turns(event):
    if not event.huf_conversation:
        return [event]
    rows = frappe.get_all(EVENT, filters={"huf_conversation": event.huf_conversation},
                          pluck="name", order_by="creation asc, name asc", limit=bridge.MAX_HISTORY_EVENTS + 2)
    result = []
    for name in rows:
        turn = event if name == event.name else frappe.get_doc(EVENT, name)
        if (bridge.dialog_key(turn, frappe.local.site) != bridge.dialog_key(event, frappe.local.site)
                or turn.status not in ("Delivered", "Ready") or len(result) > bridge.MAX_HISTORY_EVENTS):
            denied()
        result.append(turn)
        if name == event.name:
            return result
    denied()


def project_records(sources):
    """Intersect the original cells with current row and field permissions and current values."""
    records = []
    for source in sources:
        try:
            doc = checked_doc(source["doctype"], source["name"])
            readable = {k for k, df in visible_fields(doc.meta).items() if df.fieldtype not in table_fields}
            values = {key: doc.get(key) for key, expected in source["fields"].items()
                      if (key in STANDARD or key in readable) and fingerprint(doc.get(key)) == expected}
            if values:
                records.append({"doctype": source["doctype"], "fields": values})
        except READ_ERRORS:
            continue
    return records


def _reads(turn, checks, *, include_decisions=True):
    actor = frappe.session.user == turn.requester_user
    if (not actor and (checks.get("requester_only") or dms_cards.reads(checks))
            and not dms_cards.shareable(turn, checks)):
        return False
    for check in checks.get("reads", []):
        if check.get("module") == "dms":
            if not dms_scope.recheck(check, turn.agent):
                return False
            if not actor:
                with bridge.employee_context(turn.requester_user):
                    if not dms_scope.recheck(check, turn.agent):
                        return False
            continue
        if check.get("kind") in ("proposal", "receipt") and not include_decisions:
            continue
        if check.get("kind") in ("proposal", "receipt") or check.get("module") == "analytics":
            if not actor:
                return False
            with bridge._event_context(turn, checking=True):
                recheck = analytics.recheck_disclosure if check.get("module") == "analytics" else business.recheck_disclosure
                if not recheck(check):
                    return False
        elif not business.recheck_disclosure(check):
            return False
    # Without a recorded query, an artifact cannot establish its provenance for another reader.
    return actor or not checks.get("artifacts") or bool(checks.get("reads"))


def _action_rows(event, source_readable):
    rows = []
    for name in frappe.get_all(actions.ACTION, filters={"source_event": event.name}, pluck="name", order_by="creation"):
        action = frappe.get_doc(actions.ACTION, name)
        try:
            actions._verify_offer(event, action)
        except frappe.PermissionError:
            continue
        status = action.status
        is_owner = frappe.session.user == action.requester_user
        payload = json.loads(action.payload_json)
        details = ""
        eligible = False
        if status == "Pending" and get_datetime(action.expires_at) <= now_datetime():
            status = "Expired"
        if is_owner and source_readable and status == "Pending":
            try:
                actions._prepare(payload, expected=action.target_version or "")
                details = json.dumps(payload, ensure_ascii=False, indent=2)
                eligible = True
            except actions.StaleProposal:
                status = "Stale"
            except READ_ERRORS:
                pass
        rows.append({"id": name if is_owner else "", "label": _("Proposed change"), "status": status,
                     "details": details, "can_decide": eligible})
    return rows


def _artifact(event, name):
    from frappe.core.doctype.file.managed import is_managed_file_url

    doc = frappe.get_doc("File", name)
    if not (doc.is_private and doc.owner == event.requester_user and doc.attached_to_doctype == EVENT
            and doc.attached_to_name == event.name and is_managed_file_url(doc.file_url)):
        denied()
    return doc


def require_decision_context(event):
    for turn in _turns(event):
        _can_read_source(turn)
        checks = json.loads(turn.access_checks or "{}")
        if not _reads(turn, checks, include_decisions=turn.name != event.name):
            denied()


def _view(event):
    result = {"protected": True, "text": "", "records": [], "files": [], "actions": []}
    checks = json.loads(event.access_checks or "{}")
    if (checks.get("requester_only") and frappe.session.user != event.requester_user
            and not dms_cards.shareable(event, checks)):
        return result
    complete = True
    decision_context_visible = True
    original_readable = False
    original_checks = {}
    try:
        turns = _turns(event)
    except READ_ERRORS:
        return result
    for turn in turns:
        try:
            _can_read_source(turn)
            checks = json.loads(turn.access_checks or "{}")
            if turn.name == event.name:
                original_readable = True
                original_checks = checks
                for check in checks.get("reads", []):
                    result["records"].extend(project_records(check.get("records", [])))
            if not _reads(turn, checks, include_decisions=False):
                complete = decision_context_visible = False
            elif any(check.get("kind") in ("proposal", "receipt") for check in checks.get("reads", [])):
                decisions = {"reads": [c for c in checks["reads"] if c.get("kind") in ("proposal", "receipt")]}
                if not _reads(turn, decisions):
                    complete = False
                    if turn.name != event.name:
                        decision_context_visible = False
        except READ_ERRORS:
            complete = decision_context_visible = False
    if original_readable:
        result["actions"] = _action_rows(event, decision_context_visible)
    if complete and original_readable:
        reads = original_checks.get("reads", [])
        direct_lookup = reads and all(read.get("operation") == "get_document" for read in reads)
        artifacts = original_checks.get("artifacts", [])
        if result["actions"]:
            result["text"] = _("Review the proposed change.")
        elif not direct_lookup and not artifacts:
            result["text"] = event.response or ""
        if dms_cards.reads(original_checks) and not result["actions"]:
            result["files"].extend(dms_cards.links(original_checks))
        for file_id in artifacts:
            file = _artifact(event, file_id)
            args = urlencode({"message_id": event.reply_message, "file_id": file.name})
            result["files"].append({"name": file.file_name, "url": "/api/method/dinext_huf_raven.cards.download?" + args})
    return result


def get_message_card(message_id):
    event = bound_event(message_id)
    if event:
        frappe.flags.dinext_private_response = True
        return _view(event)


def file_permission(doc, ptype=None, **kwargs):
    # A protected artifact is served only by download(), including to its owner after rights change.
    if doc and doc.get("attached_to_doctype") == EVENT:
        return False


@frappe.whitelist(methods=["GET"])
def download(message_id, file_id):
    event = bound_event(message_id)
    if not event or not isinstance(file_id, str) or file_id not in json.loads(event.access_checks or "{}").get("artifacts", []):
        denied()
    allowed = _view(event)["files"]
    url = "/api/method/dinext_huf_raven.cards.download?" + urlencode({"message_id": message_id, "file_id": file_id})
    if not any(item["url"] == url for item in allowed):
        denied()
    file = _artifact(event, file_id)
    frappe.flags.dinext_private_response = True
    frappe.local.response.update({"filename": file.file_name, "filecontent": file.get_managed_content(), "type": "download"})


def private_headers(response, **kwargs):
    if frappe.flags.get("dinext_private_response"):
        response.headers["Cache-Control"] = "private, no-store"
        response.vary.add("Cookie")
