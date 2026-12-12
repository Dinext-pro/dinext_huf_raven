"""Bind voice transcripts to their real publication and native File."""

import hashlib
from contextlib import contextmanager
from contextvars import ContextVar
from json import JSONDecodeError, loads

import frappe

JOB = "Dinext Voice Job"
_MARKER = ContextVar("dinext_voice_marker", default=None)


def fingerprint(file_doc):
    values = (file_doc.name, file_doc.get("file_url"), file_doc.get("content_hash"), file_doc.get("file_size"))
    return hashlib.sha256("\x00".join(str(value or "") for value in values).encode()).hexdigest()


@contextmanager
def allow_marker(channel, source, bot):
    token = _MARKER.set((channel, source, bot))
    try:
        yield
    finally:
        _MARKER.reset(token)


def sanitize_marker(document, _method=None):
    payload = document.json
    if isinstance(payload, str):
        try:
            payload = loads(payload)
        except JSONDecodeError:
            return
    if not isinstance(payload, dict) or "voice_transcript" not in payload:
        return
    source = payload.pop("voice_transcript")
    outgoing = (document.channel_id, source, document.bot)
    if (
        isinstance(source, str) and source == document.linked_message
        and document.is_reply and document.is_bot_message and document.bot
        and (
            _MARKER.get() == outgoing or (
                not document.is_new() and frappe.db.table_exists(JOB)
                and frappe.db.exists(JOB, {
                    "message_id": source, "channel_id": document.channel_id, "reply_message": document.name,
                })
                and frappe.db.get_value("Raven Message", document.name, "bot") == document.bot
            )
        )
    ):
        payload["voice_transcript"] = source
    document.json = payload
