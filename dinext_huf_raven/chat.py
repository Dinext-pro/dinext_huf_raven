"""Raven extension actions reusing the current employee's Huf chat APIs."""

from contextlib import nullcontext

import frappe
from frappe import _
from pypika import Case
from pypika.functions import Max
from huf.ai import artifact_api, artifact_export_api, project_api, tool_confirmation
from huf.ai.agent import chat as huf_chat
from huf.ai.voice import api as voice_api

from dinext_huf_raven import bridge, chat_stream, dms_search, progress, provenance, reply_audio
from dinext_huf_raven.chat_scope import (
    CONVERSATION, FORK, conversation_for, for_channel, selection, set_selection,
)
from dinext_huf_raven.raven_context import EVENT, denied

RECENTS = ("name", "title", "project", "modified", "model")
EVENTS = ("name", "source_message", "huf_conversation", "huf_run", "status", "modified")
FORK_MODES = {"full_history", "summary", "last_output"}


def _events(scope, limit=10):
    return frappe.get_all(
        EVENT,
        filters={"channel_id": scope.channel.name, "requester_user": scope.user, "agent": scope.agent.name},
        fields=EVENTS, order_by="creation desc, name desc", limit=limit,
    )


def _recents(scope, names):
    if not scope.channel.is_direct_message and not names:
        return []

    conversation = frappe.qb.DocType(CONVERSATION)
    pin = frappe.qb.DocType("Conversation Pin")
    pins = (
        frappe.qb.from_(pin)
        .select(pin.conversation, Max(pin.pinned_at).as_("pinned_at"))
        .where(pin.user == scope.user)
        .groupby(pin.conversation)
    ).as_("raven_pins")
    is_pinned = Case().when(pins.pinned_at.isnotnull(), 1).else_(0)
    query = (
        frappe.qb.from_(conversation)
        .left_join(pins).on(pins.conversation == conversation.name)
        .select(*(conversation[field] for field in RECENTS), is_pinned.as_("pinned"))
        .where((conversation.agent == scope.agent.name) & (conversation.owner == scope.user)
               & (conversation.status == "Active"))
        .orderby(is_pinned, pins.pinned_at, conversation.modified, order=frappe.qb.desc)
        .limit(25)
    )
    if not scope.channel.is_direct_message:
        query = query.where(conversation.name.isin(names))
    return query.run(as_dict=True)

def _active_conversation(scope, name):
    if not name:
        return None
    try:
        return conversation_for(scope, name)
    except (frappe.PermissionError, frappe.DoesNotExistError):
        return None


def window(channel_id, bot_user=None, conversation=None):
    progress.restore(channel_id)
    scope = for_channel(channel_id, bot_user)
    if not scope:
        return {"enabled": False}
    events = _events(scope)
    if scope.channel.is_direct_message:
        for event in events:
            if event.status == "Running":
                event.preview = chat_stream.read(event.name, scope.user)
    names = list(dict.fromkeys(row.huf_conversation for row in events if row.huf_conversation))
    active = _active_conversation(scope, conversation or selection(scope) or (names[0] if names else None))
    agent = scope.agent
    recent = _recents(scope, names)
    result = {
        "enabled": True,
        "agent": {
            "name": agent.name, "title": agent.agent_name, "model": agent.model,
            "bot_user": scope.bot.raven_user,
            "starter_prompts": [row.prompt_text for row in agent.starter_prompts or () if row.prompt_text],
            "voice_enabled": bool(agent.voice_enabled and agent.voice_engine),
            "tts_enabled": reply_audio.enabled(scope),
        },
        "conversations": [row for row in recent if _active_conversation(scope, row.name)],
        "projects": project_api.list_projects("Open") if frappe.has_permission("HUF Project", "read") else [],
        "events": events,
        "active": active.name if active else None,
        "private_chat": bool(scope.channel.is_direct_message),
        "can_create_project": bool(frappe.has_permission("HUF Project", "create")),
    }
    if active:
        with provenance.allow_conversation(active.name, scope.user):
            result.update({
                "history": _panel_history(active.name, scope.user),
                "artifacts": artifact_api.list_conversation_artifacts(active.name),
                "confirmations": tool_confirmation.get_pending(active.name)["confirmations"],
            })
    frappe.flags.dinext_private_response = True
    return result


def _visible_history(name):
    records = {
        row.conversation_index: row for row in frappe.get_all(
            "Agent Message", filters={"conversation": name},
            fields=["name", "conversation_index", "visibility", "record_kind"], limit=200,
            order_by="conversation_index asc",
        )
    }
    history = []
    for item in huf_chat.get_history(name):
        row = records.get(item["conversation_index"])
        role = "assistant" if item["role"] == "agent" else item["role"]
        if (
            row and role in {"user", "assistant"}
            and row.visibility not in {"internal", "hidden"}
            and row.record_kind not in {"tool_call", "tool_result", "system_note"}
        ):
            if role == "user":
                item = {**item, "content": dms_search.visible_prompt(item.get("content"))}
            history.append({**item, "name": row.name, "role": role})
    return history


def _panel_history(conversation, user):
    history = _visible_history(conversation)
    replies = {row["name"]: row for row in history if row["role"] == "assistant"}
    if replies:
        feedback = frappe.get_all(
            "Agent Run Feedback", filters={"owner": user, "agent_message": ["in", list(replies)]},
            fields=["agent_message", "feedback"], order_by="creation desc, name desc",
        )
        for vote in feedback:
            reply = replies.pop(vote.agent_message, None)
            if reply is not None:
                reply["feedback"] = vote.feedback
    return history


def _feedback(scope, conversation, data):
    message = data.get("message")
    if not any(row["name"] == message and row["role"] == "assistant" for row in _visible_history(conversation.name)):
        denied()
    feedback = data.get("feedback")
    if feedback not in {"Thumbs Up", "Thumbs Down"}:
        frappe.throw(_("This feedback is unavailable."))
    document = frappe.get_doc({
        "doctype": "Agent Run Feedback", "agent_message": message, "feedback": feedback,
        "comments": data.get("comments"), "agent": scope.agent.name,
        "provider": scope.agent.provider, "model": conversation.model or scope.agent.model,
    })
    document.insert()
    return {"name": document.name}


def _required_scope(channel_id, bot_user):
    scope = for_channel(channel_id, bot_user)
    if not scope:
        denied()
    frappe.flags.dinext_private_response = True
    return scope


def _project_title(value):
    title = str(value or "").strip()[:140]
    if not title:
        frappe.throw(_("Enter a title."))
    return title


def _set_title(conversation, title):
    conversation.title = _project_title(title)
    conversation.save()
    return {"conversation": conversation.name}


def _fork(scope, conversation, data):
    mode = data.get("mode")
    if mode not in FORK_MODES:
        frappe.throw(_("This fork mode is unavailable."))
    result = huf_chat.fork_conversation(
        conversation.name, mode, title=data.get("title"), project=data.get("project"),
    )
    name = result.get("conversation_id")
    if not name:
        raise frappe.ValidationError(_("Unable to open the new conversation."))
    frappe.get_doc({
        "doctype": FORK, "conversation": name, "parent_conversation": conversation.name,
    }).insert(ignore_permissions=True)
    set_selection(scope, name)
    return {"conversation": name}


def _owned_event(scope, name):
    event = frappe.get_doc(EVENT, name)
    if (
        event.requester_user != scope.user or event.channel_id != scope.channel.name
        or event.agent != scope.agent.name or event.raven_bot != scope.bot.name
    ):
        denied()
    return event


def _stop(scope, data):
    from huf.ai.run_control import cancel_agent_run

    event = _owned_event(scope, data.get("event"))
    locked = frappe.get_doc(EVENT, event.name, for_update=True)
    if locked.status == "Pending":
        frappe.db.set_value(EVENT, locked.name, {"status": "Denied", "response": _("Run cancelled.")})
        progress.changed(locked)
        return {"status": "cancelled"}
    run = bridge._run_record(locked)
    if run and locked.status == "Running" and locked.huf_conversation:
        parent = conversation_for(scope, locked.huf_conversation)
        with provenance.allow_conversation(parent.name, scope.user):
            return cancel_agent_run(run.name)
    return {"status": locked.status.lower()}


def _retry(scope, data):
    from raven.api.raven_message import send_message_with_attachments

    event = _owned_event(scope, data.get("event"))
    if event.status not in {"Failed", "Denied", "Uncertain", "Delivered"}:
        frappe.throw(_("Wait for this request to finish first."))
    route = bridge.authorize_event(event)
    source = route.message
    attachments = [{
        "file_url": item["file_url"], "file_name": item["file_name"],
    } for item in route.files]
    if route.voice_file:
        attachments.append({
            "file_url": source.file, "file_size": source.file_size,
            "voice": frappe.parse_json(source.json or "{}"),
        })
    return send_message_with_attachments(
        channel_id=source.channel_id, content=source.text, files=attachments, is_reply=source.is_reply,
        linked_message=source.linked_message, link_doctype=source.link_doctype, link_document=source.link_document,
        client_id=data.get("client_id"),
    )


def _confirmed_tool(conversation, action, data):
    confirmations = tool_confirmation.get_pending(conversation.name)["confirmations"]
    confirmation = next((row for row in confirmations if row.get("id") == data.get("confirmation")), None)
    if not confirmation:
        denied()
    return tool_confirmation.decide(confirmation["id"], action == "approve_tool")


def _artifact(conversation, action, data):
    name = data.get("artifact")
    if frappe.db.get_value("Artifact", name, "conversation") != conversation.name:
        denied()
    if action == "export":
        return artifact_export_api.preview_artifact_file(name, data.get("format"))
    return artifact_api.get_artifact(name)


def _pick(scope, name):
    set_selection(scope, name)
    return {"conversation": name}


def _voice_session_key(session_id):
    return f"dinext-raven-voice-session:{session_id}"


def _start_voice(scope, selected):
    name = selected.name if selected else None
    access = provenance.allow_conversation(name, scope.user) if name else nullcontext()
    with access:
        response = voice_api.start_session(scope.agent.name, conversation_id=name)
    session_id = response.get("session_id")
    if session_id:
        frappe.cache().set_value(
            _voice_session_key(session_id),
            [scope.user, scope.channel.name, scope.agent.name],
            expires_in_sec=3600,
        )
    return response


def _end_voice(scope, session_id):
    if not session_id:
        return None
    key = _voice_session_key(session_id)
    if frappe.cache().get_value(key) == [scope.user, scope.channel.name, scope.agent.name]:
        voice_api.end_session(scope.agent.name, session_id=session_id)
        frappe.cache().delete_value(key)


def _conversation_action(scope, parent, operation, data):
    if operation == "open":
        return _pick(scope, parent.name)
    if operation == "rename":
        return _set_title(parent, data.get("title"))
    if operation == "pin":
        return project_api.pin_conversation(parent.name)
    if operation == "unpin":
        return project_api.unpin_conversation(parent.name)
    if operation == "move":
        return project_api.set_conversation_project(parent.name, project=data.get("project"))
    if operation == "fork":
        return _fork(scope, parent, data)
    if operation in {"approve_tool", "reject_tool"}:
        return _confirmed_tool(parent, operation, data)
    if operation == "speak_reply":
        return reply_audio.speak_reply(scope, parent, data.get("message"), visible_history=_visible_history)
    if operation == "feedback":
        return _feedback(scope, parent, data)
    if operation in {"artifact", "export"}:
        return _artifact(parent, operation, data)
    frappe.throw(_("This chat action is unavailable."))


def action(channel_id, operation, bot_user=None, conversation=None, payload=None):
    scope = _required_scope(channel_id, bot_user)
    data = frappe.parse_json(payload) if isinstance(payload, str) else (payload or {})
    if not isinstance(data, dict):
        frappe.throw(_("Invalid chat parameters."))
    if operation == "stop":
        return _stop(scope, data)
    if operation == "retry":
        return _retry(scope, data)
    if operation == "create_project":
        return project_api.create_project(
            _project_title(data.get("title")), description=data.get("description"),
            instructions=data.get("instructions"), default_agent=scope.agent.name,
        )
    if operation == "new":
        if not scope.channel.is_direct_message:
            denied()
        with provenance.allow_conversation_creation(scope.user):
            response = huf_chat.create_conversation(
                scope.agent.name, channel=bridge.PRIVATE_CHANNEL, project=data.get("project"),
            )
        return _pick(scope, response["conversation_id"])
    if operation == "end_voice":
        return _end_voice(scope, data.get("session_id"))
    if operation == "start_voice":
        selected = conversation_for(scope, conversation) if conversation else None
        return _start_voice(scope, selected)
    selected = conversation_for(scope, conversation)
    with provenance.allow_conversation(selected.name, scope.user):
        return _conversation_action(scope, selected, operation, data)
