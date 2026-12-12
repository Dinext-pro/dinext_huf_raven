"""Resolve an incoming Raven message and its current audience from site records."""

import hashlib
import json
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

import frappe
from bs4 import BeautifulSoup
from frappe import _

from dinext_huf_raven import bots


EVENT = "Dinext AI Event"
FILE_TYPES = {"File", "Image"}
VOICE_TYPE = "Voice"
ATTACHMENT_TYPES = FILE_TYPES | {VOICE_TYPE}


def denied():
    raise frappe.PermissionError(_("Access to this assistant request has changed."))


def is_human_message(message, user):
    return bool(
        user and user not in {"Guest", "Administrator"} and message.owner == user
        and message.message_type in {"Text", *ATTACHMENT_TYPES}
        and not message.is_bot_message and not message.bot and not message.notification
    )


def mentions_bot(message, bot_user):
    if message.is_forwarded or not message.text or not any(row.user == bot_user for row in message.mentions or []):
        return False
    # Raven populates child rows from the composer span. Require the span as
    # well because a File message with no caption skips Raven's HTML parser.
    soup = BeautifulSoup(message.text, "html.parser")
    mentions = soup.find_all("span", attrs={"data-type": "userMention", "data-id": bot_user})
    return any(not mention.find_parent(["blockquote", "pre", "code"]) for mention in mentions)


def is_private_pair(channel, pair, members):
    if not channel.is_direct_message or channel.is_self_message or len(pair) != 2 or members != pair:
        return False
    peers = {channel.dm_user_1, channel.dm_user_2}
    # Older DMs can predate Raven's denormalized peer fields.
    return peers == pair or not any(peers)


def local_file_url(url):
    """Allow local Frappe attachments, including URL-encoded file names."""
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    path = unquote(parsed.path)
    return (
        not parsed.scheme and not parsed.netloc and not parsed.query and not parsed.fragment
        and path.startswith(("/private/files/", "/files/")) and "\\" not in path
        and not any(part in {".", ".."} for part in path.split("/"))
        and not any(ord(char) < 32 for char in path)
    )


def member_ids(channel_id, for_update=False):
    # Raven's per-channel cache is suitable for UI. Delivery needs the live audience.
    return set(frappe.db.get_values(
        "Raven Channel Member", {"channel_id": channel_id}, "user_id", pluck=True, limit=3, for_update=for_update,
    ))


def check_channel(channel, user, bot_user, for_update=False):
    if channel.is_archived or channel.is_ai_thread or not channel.has_permission("read", user=user):
        denied()
    pair = {user, bot_user}
    if channel.is_direct_message:
        if not is_private_pair(channel, pair, member_ids(channel.name, for_update=for_update)):
            denied()
        return
    for participant in pair:
        if not frappe.db.get_value("Raven Channel Member", {"channel_id": channel.name, "user_id": participant},
                                   "name", for_update=for_update):
            denied()
    if channel.workspace and not frappe.db.get_value(
        "Raven Workspace Member", {"workspace": channel.workspace, "user": user}, "name", for_update=for_update
    ):
        denied()


@dataclass
class Route:
    message: object
    channel: object
    root_channel: str
    dialog_id: str
    bot: object
    agent: object
    direct: bool
    files: list = field(default_factory=list)
    context_messages: list = field(default_factory=list)
    voice_file: dict | None = None


def _thread_root(channel, user):
    origin = frappe.get_doc("Raven Message", channel.name)
    if not origin.is_thread or channel.channel_name != origin.name or not origin.has_permission("read", user=user):
        denied()
    root = frappe.get_doc("Raven Channel", origin.channel_id)
    if root.is_thread or not root.has_permission("read", user=user):
        denied()
    return origin, root


def mentioned_assistants(message):
    if (message.is_forwarded or message.is_bot_message or message.notification or message.bot
            or message.message_type not in {"Text", *FILE_TYPES}):
        return set()
    return {
        name for name in bots.managed_users({row.user for row in message.mentions or [] if row.user})
        if mentions_bot(message, name)
    }


def _thread_assistant(message, channel, origin, root):
    """Use a verified root, then an earlier turn, then a single explicit addressee.

    Raven can create a thread even when the root was never accepted by the
    adapter. A mention selects a recipient, never the original author's rights.
    """
    if root.is_direct_message:
        peers = member_ids(root.name) - {frappe.session.user}
        return next(iter(peers)) if len(peers) == 1 else None
    active = {"root_channel": root.name, "status": ["not in", ["Denied", "Failed", "Uncertain"]]}
    bot = frappe.db.get_value(
        EVENT, {**active, "channel_id": root.name, "source_message": origin.name}, "raven_bot",
    )
    if not bot and origin.is_bot_message:
        bot = frappe.db.get_value(
            EVENT, {**active, "channel_id": root.name, "reply_message": origin.name,
                    "status": "Delivered"}, "raven_bot",
        )
    if not bot:
        prior = {**active, "channel_id": channel.name}
        if message:
            prior["creation"] = ["<", message.creation]
        earlier = frappe.get_all(EVENT, filters=prior, pluck="raven_bot", distinct=True, limit=2,
                                 order_by="raven_bot")
        if len(earlier) > 1:
            return None
        bot = earlier[0] if earlier else None
    if bot:
        return bots.raven_user_for_bot(bot)
    mentioned = mentioned_assistants(origin)
    return next(iter(mentioned)) if len(mentioned) == 1 else None


def _quoted_message(message, channel, user):
    if not (message.is_reply and message.linked_message and not message.is_forwarded):
        return None
    quoted = frappe.get_doc("Raven Message", message.linked_message)
    if quoted.channel_id != channel.name or not quoted.has_permission("read", user=user):
        denied()
    return quoted


def _delivered_reply(quoted, channel):
    if not quoted or not quoted.is_bot_message or not quoted.bot:
        return None
    return frappe.db.get_value(
        EVENT, {"reply_message": quoted.name, "channel_id": channel.name, "status": "Delivered"},
        ["raven_bot", "agent", "dialog_id", "source_message"], as_dict=True,
    )


def _recipient(message, channel, root, origin, quoted, reply, user):
    if root.is_direct_message:
        peers = member_ids(root.name) - {user}
        return next(iter(peers)) if len(peers) == 1 else None

    if message.message_type != VOICE_TYPE:
        mentioned = mentioned_assistants(message)
        if mentioned:
            # A single Raven message has one durable event. A second assistant mention is ambiguous.
            return next(iter(mentioned)) if len(mentioned) == 1 else None

    if reply and quoted.bot == bots.raven_user_for_bot(reply.raven_bot):
        return quoted.bot
    if origin:
        return _thread_assistant(message, channel, origin, root)
    return None


def route_message(message, settings):
    user = frappe.session.user
    if not is_human_message(message, user) or not settings.enabled:
        denied()
    channel = frappe.get_doc("Raven Channel", message.channel_id)
    if not (channel.is_direct_message or channel.is_thread or message.mentions
            or (message.is_reply and message.linked_message and not message.is_forwarded)):
        denied()
    if not message.has_permission("read", user=user):
        denied()

    origin, root = _thread_root(channel, user) if channel.is_thread else (None, channel)
    quoted = _quoted_message(message, channel, user)
    reply = _delivered_reply(quoted, channel)
    recipient = _recipient(message, channel, root, origin, quoted, reply, user)
    binding = bots.binding_for_raven_user(recipient)
    if not binding:
        denied()
    agent, bot = binding
    check_channel(channel, user, bot.raven_user)
    if origin:
        check_channel(root, user, bot.raven_user)

    context = []
    dialog = channel.name if channel.is_direct_message else message.name
    if reply and quoted.bot == bot.raven_user and reply.raven_bot == bot.name and reply.agent == agent.name:
        context.append(quoted)
        if not channel.is_direct_message:
            dialog = reply.dialog_id
    if origin:
        dialog = "thread:" + channel.name
        context.insert(0, origin)
        if origin.is_bot_message and origin.bot == bot.raven_user:
            original_reply = _delivered_reply(origin, root)
            if original_reply and original_reply.raven_bot == bot.name and original_reply.agent == agent.name:
                parent = frappe.get_doc("Raven Message", original_reply.source_message)
                if parent.channel_id == root.name and parent.has_permission("read", user=user):
                    context.insert(0, parent)

    return Route(message, channel, root.name, dialog, bot, agent, bool(channel.is_direct_message),
                 context_messages=context)


def _attached_file(message, user):
    if not local_file_url(message.file):
        denied()
    name = frappe.db.get_value("File", {
        "attached_to_doctype": "Raven Message", "attached_to_name": message.name,
        "attached_to_field": "file", "file_url": message.file, "owner": user,
    })
    if not name:
        denied()
    from dinext_huf_raven.dms_scope import managed_file

    doc = frappe.get_doc("File", name)
    if doc.is_folder or not doc.has_permission("read", user=user) or managed_file(doc):
        denied()
    return {
        "file_id": doc.name, "file_name": doc.file_name, "file_url": doc.file_url,
        "is_image": message.message_type == "Image", "content_hash": doc.content_hash,
    }


def source_digest(route, include_context=True):
    # A thread flag, reactions and read receipts change independently of the prompt.
    data = [
        route.message.content, route.message.message_type, route.message.link_doctype,
        route.message.link_document, route.files,
    ]
    if include_context and route.context_messages:
        # Keep the digest stable for existing conversations that have no linked ERP context.
        data.append([(m.name, m.content, m.link_doctype, m.link_document) if m.link_doctype or m.link_document
                     else (m.name, m.content) for m in route.context_messages])
    if route.voice_file:
        data.append(route.voice_file)
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def authorize_event(event):
    """Recheck the persisted source, principal, agent, current membership and attachments."""
    if not event.requester_user or event.requester_user != frappe.session.user:
        denied()
    message = frappe.get_doc("Raven Message", event.source_message)
    route = route_message(message, frappe.get_single("Dinext AI Settings"))
    checks = json.loads(event.access_checks or "{}")
    if not checks.get("route_version") and route.channel.is_thread and event.dialog_id == route.channel.name:
        route.dialog_id = event.dialog_id
    if (event.channel_id, event.root_channel, event.dialog_id, event.raven_bot, event.agent) != (
        route.channel.name, route.root_channel, route.dialog_id, route.bot.name, route.agent.name,
    ):
        denied()
    for source in (message, *route.context_messages):
        if source.link_doctype or source.link_document:
            if not (source.link_doctype and source.link_document):
                denied()
            frappe.get_doc(source.link_doctype, source.link_document).check_permission("read")
    parts = json.loads(event.source_parts or "[]")
    if message.message_type in ATTACHMENT_TYPES and message.name not in parts:
        parts.append(message.name)
    for name in parts:
        part = message if name == message.name else frappe.get_doc("Raven Message", name)
        voice_source = name == message.name and part.message_type == VOICE_TYPE
        if not (
            is_human_message(part, event.requester_user) and (voice_source or part.message_type in FILE_TYPES)
            and part.channel_id == event.channel_id and part.has_permission("read")
        ):
            denied()
        attachment = _attached_file(part, event.requester_user)
        if voice_source:
            route.voice_file = attachment
        else:
            route.files.append(attachment)
    # The visible text of an anchor can stay unchanged while its target changes.
    if checks.get("dms_markup") and hashlib.sha256((message.text or "").encode()).hexdigest() != checks["dms_markup"]:
        denied()
    if checks.get("source") and checks["source"] != source_digest(route, include_context=bool(checks.get("route_version"))):
        denied()
    return route
