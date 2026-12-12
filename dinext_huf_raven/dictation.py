"""Dictate into the current Raven draft with the administrator-selected Huf agent."""

import frappe
from huf.ai.agent.access import TRIGGER_DIRECT_API, resolve_run_identity_and_authorize

from dinext_huf_raven.raven_context import denied


def _employee():
    user = frappe.session.user
    if user in (None, "Guest", "Administrator") or not frappe.db.exists(
        "Raven User", {"user": user, "type": "User", "enabled": 1}
    ):
        denied()
    return user


def _agent(config, *, addressed=None):
    if not (config.enabled and config.enable_dictation):
        denied()
    agent = addressed if addressed and addressed.stt_model else None
    if agent is None and config.dictation_agent:
        agent = frappe.get_doc("Agent", config.dictation_agent)
    if not agent or agent.disabled or not agent.stt_model:
        denied()
    user = frappe.session.user
    identity = resolve_run_identity_and_authorize(agent, TRIGGER_DIRECT_API, {"user": user})
    if not identity.authorized or identity.run_as_user != user:
        denied()
    return agent


def _check_channel(channel_id, user):
    if not isinstance(channel_id, str) or not channel_id or len(channel_id) > 140:
        denied()
    channel = frappe.get_doc("Raven Channel", channel_id)
    channel.check_permission("read")
    if channel.is_archived:
        denied()
    if channel.is_thread:
        root = frappe.get_doc("Raven Message", channel.name)
        root.check_permission("read")
        parent = frappe.get_doc("Raven Channel", root.channel_id)
        parent.check_permission("read")
        if parent.is_archived:
            denied()
    if channel.is_direct_message and not frappe.db.exists("Raven Channel Member", {"channel_id": channel.name, "user_id": user}):
        denied()


def settings():
    try:
        _employee()
    except frappe.PermissionError:
        return {"enabled": False}
    config = frappe.get_single("Dinext AI Settings")
    enabled = False
    if config.enabled and config.enable_dictation:
        try:
            enabled = bool(_agent(config))
        except (frappe.PermissionError, frappe.DoesNotExistError):
            pass
    return {"enabled": enabled, "max_seconds": 30, "max_bytes": 1048576}


def transcribe(channel_id, filename, b64data):
    from huf.ai.audio_service import transcribe_dictation

    user = _employee()
    config = frappe.get_single("Dinext AI Settings")
    if not config.enabled or not config.enable_dictation:
        denied()
    _check_channel(channel_id, user)
    agent = _agent(config)
    language = getattr(frappe.local, "lang", None)
    result = transcribe_dictation(agent_name=agent.name, filename=filename, b64data=b64data, language=language)
    # Discard the transcript if room, principal or chosen agent changed while the provider was working.
    _check_channel(channel_id, user)
    current = frappe.get_single("Dinext AI Settings")
    if not current.enabled or not current.enable_dictation or _agent(current).name != agent.name:
        denied()
    if getattr(frappe.local, "flags", None) is not None:
        frappe.flags.dinext_private_response = True
    return {"text": result["text"]}
