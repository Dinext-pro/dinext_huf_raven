"""Current Raven permissions and native file references for voice jobs."""

from urllib.parse import urlsplit

import frappe
from huf.permissions import can_read_file

from dinext_huf_raven.raven_context import denied, local_file_url


def _member(channel_id, user, lock):
    return frappe.db.get_value(
        "Raven Channel Member", {"channel_id": channel_id, "user_id": user}, "name", for_update=lock
    )


def check_room(channel_id, user, *, write=False, lock=False):
    if not isinstance(channel_id, str) or not channel_id or len(channel_id) > 140:
        denied()
    channel = frappe.get_doc("Raven Channel", channel_id, for_update=lock)
    channel.check_permission("read")
    parent = channel
    if channel.is_thread:
        root = frappe.get_doc("Raven Message", channel.name)
        root.check_permission("read")
        parent = frappe.get_doc("Raven Channel", root.channel_id, for_update=lock)
        parent.check_permission("read")
    if write and (channel.is_archived or parent.is_archived or not _member(channel.name, user, lock)):
        denied()
    if parent.is_direct_message or parent.type not in {"Open", "Public"}:
        if not _member(parent.name, user, lock):
            denied()
    if parent.workspace and not frappe.db.get_value(
        "Raven Workspace Member", {"workspace": parent.workspace, "user": user}, "name", for_update=lock
    ):
        denied()
    return channel


def _published_file(message, lock):
    path = urlsplit(message.file or "").path
    if message.message_type != "Voice" or not local_file_url(path):
        denied()
    file_id = frappe.db.get_value(
        "File",
        {
            "attached_to_doctype": "Raven Message", "attached_to_name": message.name,
            "attached_to_field": "file", "file_url": path,
        },
        "name",
        for_update=lock,
    )
    if not file_id:
        denied()
    return frappe.get_doc("File", file_id, for_update=lock)


def target(channel_id, user, message_id=None, file_id=None, *, write=False, lock=False):
    message = None
    if message_id:
        message = frappe.get_doc("Raven Message", message_id, for_update=lock)
        if channel_id and message.channel_id != channel_id:
            denied()
        channel_id = message.channel_id
    check_room(channel_id, user, write=write, lock=lock)
    if message:
        message.check_permission("read")
        file_doc = _published_file(message, lock)
    else:
        file_doc = frappe.get_doc("File", file_id, for_update=lock)
        if (
            file_doc.owner != user or not file_doc.is_private or file_doc.attached_to_name
            or file_doc.attached_to_doctype not in (None, "", "Raven Message")
            or not local_file_url(file_doc.file_url)
        ):
            denied()
    if not can_read_file(file_doc):
        denied()
    return message, file_doc
