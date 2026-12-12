"""Authorize Huf chat operations in the employee's current Raven context."""

from dataclasses import dataclass

import frappe

from dinext_huf_raven import bridge, dictation
from dinext_huf_raven.raven_context import EVENT, _thread_assistant, _thread_root, check_channel, denied
from dinext_huf_raven.voice_access import check_room

CONVERSATION = "Agent Conversation"
FORK = "Dinext Chat Fork"
CACHE = "dinext_raven_chat"


@dataclass(frozen=True)
class ChatScope:
    channel: object
    user: str
    agent: object
    bot: object


def _read_latest_bot(channel_id, user):
    return frappe.db.get_value(
        EVENT, {"channel_id": channel_id, "requester_user": user}, "raven_bot", order_by="creation desc, name desc",
    )


def for_channel(channel_id, bot_user=None):
    from dinext_huf_raven.bots import binding_for_raven_user

    user = dictation._employee()
    channel = check_room(channel_id, user)
    if not bot_user and channel.is_direct_message:
        bot_user = next((name for name in (channel.dm_user_1, channel.dm_user_2) if name and name != user), None)
    root = None
    if channel.is_thread:
        if channel.is_ai_thread:
            return None
        origin, root = _thread_root(channel, user)
        if not bot_user:
            bot_user = _thread_assistant(None, channel, origin, root)
    if not bot_user and not channel.is_thread:
        bot_name = _read_latest_bot(channel.name, user)
        if bot_name:
            bot_user = frappe.db.get_value("Raven Bot", bot_name, "raven_user")
    if not bot_user:
        return None
    binding = binding_for_raven_user(bot_user)
    if not binding:
        return None
    agent, bot = binding
    check_channel(channel, user, bot.raven_user)
    if root:
        check_channel(root, user, bot.raven_user)
    return ChatScope(channel, user, agent, bot)


def _parent(name):
    if frappe.db.table_exists(FORK):
        return frappe.db.get_value(FORK, name, "parent_conversation")
    return None


def _check_conversation_identity(scope, doc):
    if (
        doc.owner != scope.user or doc.agent != scope.agent.name
        or doc.status in {"Trashed", "Deleted"} or doc.get("execution_host") == "desktop"
    ):
        denied()


def conversation_for(scope, name):
    """Honor Huf ownership and recheck any linked Raven/ERP inputs before exposing history."""
    if not name:
        denied()
    selected = frappe.get_doc(CONVERSATION, name)
    cursor = selected
    processed = set()
    in_room = False
    while cursor:
        _check_conversation_identity(scope, cursor)
        if cursor.name in processed or len(processed) >= 15:
            denied()
        processed.add(cursor.name)
        history = frappe.get_all(
            EVENT, filters={"huf_conversation": cursor.name},
            pluck="name", limit=bridge.MAX_HISTORY_EVENTS + 1,
        )
        if len(history) > bridge.MAX_HISTORY_EVENTS:
            denied()
        for event_id in history:
            event = frappe.get_doc(EVENT, event_id)
            if event.requester_user != scope.user:
                denied()
            bridge.authorize_event(event)
            bridge._check_reads(event, include_parent=False)  # Parents are checked by the loop.
            in_room |= event.channel_id == scope.channel.name
        parent = _parent(cursor.name)
        cursor = frappe.get_doc(CONVERSATION, parent) if parent else None
    if not scope.channel.is_direct_message and not in_room:
        denied()
    return selected


def _selection_key(scope):
    return frappe.as_json([scope.user, scope.channel.name, scope.agent.name])


def set_selection(scope, conversation):
    frappe.cache().hset(CACHE, _selection_key(scope), conversation)


def selection(scope):
    return frappe.cache().hget(CACHE, _selection_key(scope))


def selected_for_event(event):
    direct = bool(frappe.db.get_value("Raven Channel", event.channel_id, "is_direct_message"))
    scope = ChatScope(
        channel=frappe._dict(name=event.channel_id, is_direct_message=direct), user=event.requester_user,
        agent=frappe._dict(name=event.agent), bot=frappe._dict(name=event.raven_bot),
    )
    name = selection(scope)
    if name:
        try:
            return conversation_for(scope, name)
        except (frappe.PermissionError, frappe.DoesNotExistError):
            return None
    return None
