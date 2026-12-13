"""Synthesize a visible assistant reply for the employee's personal Raven panel."""

import base64
import re

import frappe
from frappe.utils import strip_html
from huf.ai.handlers import media
from huf.ai.whatsapp.send_file import sniff_audio_mime
from huf.ai.whatsapp.voice_reply import plain_text

from dinext_huf_raven.chat_scope import conversation_for, for_channel
from dinext_huf_raven.raven_context import denied

MAX_REPLY_CHARS = 2400
MAX_AUDIO_BYTES = 4 * 1024 * 1024
SPEECH_TIMEOUT = 20
_ASK_USER_BLOCK = re.compile(r"\x60{3}ask-user[^\S\r\n]*\r?\n[\s\S]*?(?:\r?\n\x60{3}|\Z)")


def enabled(scope):
    return bool(scope.channel.is_direct_message and getattr(scope.agent, "tts_model", None))


def _reply(conversation, message_id, visible_history):
    if not isinstance(message_id, str) or not message_id or len(message_id) > 140:
        denied()
    for row in visible_history(conversation.name):
        if row["name"] == message_id and row["role"] == "assistant":
            content = row.get("content")
            return content if isinstance(content, str) else ""
    denied()


def _audio_mime(content, audio_format):
    if not isinstance(content, bytes) or not content or len(content) > MAX_AUDIO_BYTES:
        return None
    if audio_format == "mp3" and sniff_audio_mime(content) == "audio/mpeg":
        return "audio/mpeg"
    if audio_format == "wav" and content[:4] == b"RIFF" and content[8:12] == b"WAVE":
        return "audio/wav"
    return None


def speak_reply(scope, conversation, message_id, *, visible_history):
    if not scope.channel.is_direct_message or conversation.owner != scope.user:
        denied()

    stored_content = _reply(conversation, message_id, visible_history)
    text = plain_text(strip_html(_ASK_USER_BLOCK.sub("", stored_content)))
    if not enabled(scope) or not 0 < len(text) <= MAX_REPLY_CHARS:
        return {"available": False}
    try:
        config = media._resolve_tts_config(scope.agent)
        content, audio_format = media._generate_speech_bytes(config, text, timeout=SPEECH_TIMEOUT)
    except Exception:
        frappe.logger("dinext_huf_raven").warning("Assistant reply speech synthesis failed.")
        return {"available": False}
    mime_type = _audio_mime(content, audio_format)
    if not mime_type:
        return {"available": False}

    # End this read-only transaction so a permission recheck sees committed changes.
    frappe.db.rollback()
    current = for_channel(scope.channel.name, scope.bot.raven_user)
    if not current or not enabled(current) or current.user != scope.user or current.agent.name != scope.agent.name:
        denied()
    current_conversation = conversation_for(current, conversation.name)
    if _reply(current_conversation, message_id, visible_history) != stored_content:
        denied()
    return {"audio_base64": base64.b64encode(content).decode("ascii"), "mime_type": mime_type}
