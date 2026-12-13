"""Maintain stable Raven identities and authorize them against current Huf state."""

import frappe

from huf.ai.agent.access import TRIGGER_DIRECT_API, resolve_run_identity_and_authorize


MAPPING = "Dinext AI Bot"
_FIELDS = ["name", "agent", "raven_bot", "raven_user", "legacy"]


def _lookup(filters, *, for_update=False):
    if frappe.db.table_exists(MAPPING):
        return frappe.db.get_value(MAPPING, filters, _FIELDS, as_dict=True, for_update=for_update)
    return None


def _document(doctype, name, *, for_update=False):
    if name:
        try:
            return frappe.get_doc(doctype, name, for_update=for_update)
        except frappe.DoesNotExistError:
            pass
    return None


def _configured_for_chat(agent):
    # Agent.validate requires persistent conversations for Allow Chat.
    if not (agent and not agent.disabled and agent.allow_chat and agent.persist_conversation
            and agent.provider and agent.model):
        return False
    model = frappe.db.get_value("AI Model", agent.model, ["provider", "model_name", "modalities"], as_dict=True)
    if not model or model.provider != agent.provider or not model.model_name:
        return False
    modalities = {item.strip() for item in (model.modalities or "").split(",")} - {""}
    if modalities and "Text" not in modalities:
        return False
    provider = _document("AI Provider", agent.provider)
    if not provider:
        return False
    if provider.is_local_llm:
        return bool(provider.api_base_url or provider.url)
    try:
        return bool(provider.get_password("api_key", raise_exception=False))
    except frappe.ValidationError:
        frappe.clear_last_message()
        return False


_ERP_MUTATIONS = {
    "Create Document", "Create Multiple Documents", "Update Document", "Update Multiple Documents",
    "Delete Document", "Delete Multiple Documents", "Submit Document", "Cancel Document",
    "Get Amended Document", "Set Value", "Attach File to Document",
}
_WRITE_PERMISSIONS = {"create", "write", "delete", "submit", "cancel"}


def _tools_allow_raven(agent):
    for row in agent.agent_tool or []:
        tool = frappe.db.get_value(
            "Agent Tool Function", row.tool,
            ["types", "required_permission", "requires_confirmation", "is_outbound"], as_dict=True,
        )
        if not tool:
            return False
        if ((tool.types in _ERP_MUTATIONS or tool.required_permission in _WRITE_PERMISSIONS)
                and not (tool.requires_confirmation or tool.is_outbound)):
            return False
    return True


def _native_pair(bot_name, raven_user=None):
    bot = _document("Raven Bot", bot_name)
    if not bot or bot.is_ai_bot or not bot.raven_user or (raven_user and bot.raven_user != raven_user):
        return None, None
    profile = _document("Raven User", bot.raven_user)
    if not profile or profile.type != "Bot" or profile.bot != bot.name or profile.user:
        return None, None
    return bot, profile


def _is_requester(user):
    return bool(user and user != "Guest" and frappe.db.exists("User", {"name": user, "enabled": 1})
                and frappe.db.exists("Raven User", {"name": user, "user": user, "enabled": 1, "type": "User"}))


def _active_pair(mapping):
    if not mapping:
        return None
    agent = _document("Agent", mapping.agent)
    if not _configured_for_chat(agent) or not _tools_allow_raven(agent):
        return None
    bot, profile = _native_pair(mapping.raven_bot, mapping.raven_user)
    if profile and profile.enabled:
        return agent, bot
    return None


def active_pair(filters):
    return _active_pair(_lookup(filters))


def active_bot_names():
    if not frappe.db.table_exists(MAPPING):
        return []
    return sorted(row.raven_bot for row in frappe.get_all(MAPPING, fields=_FIELDS) if _active_pair(row))


def _can_run(agent, user):
    identity = resolve_run_identity_and_authorize(agent, TRIGGER_DIRECT_API, {"user": user})
    return identity.authorized and identity.run_as_user == user


def _authorized_pair(mapping, user, *, enabled, requester_checked=False):
    if not mapping or not enabled or (not requester_checked and not _is_requester(user)):
        return None
    pair = _active_pair(mapping)
    if pair and _can_run(pair[0], user):
        return pair
    return None


def transcription_bot(config, speech_agent):
    user = frappe.session.user
    if not config.enabled or not _is_requester(user):
        return None
    pair = active_pair({"agent": speech_agent})
    author = config.get("transcription_author")
    if not pair and author:
        pair = active_pair({"raven_bot": author})
    if pair and _can_run(pair[0], user):
        return pair[1]
    return None


def _enabled():
    return bool(frappe.get_single("Dinext AI Settings").enabled)


def bot_for_agent(agent_name: str):
    """Return this requester's eligible native Raven Bot for the Huf agent."""
    if isinstance(agent_name, str) and agent_name:
        pair = _authorized_pair(_lookup({"agent": agent_name}), frappe.session.user, enabled=_enabled())
        if pair:
            return pair[1]
    return None


def agent_for_raven_user(raven_user: str):
    """Return the accessible Huf agent name for a managed Raven profile."""
    pair = binding_for_raven_user(raven_user)
    return pair[0].name if pair else None


def binding_for_raven_user(raven_user: str):
    if isinstance(raven_user, str) and raven_user:
        return _authorized_pair(_lookup({"raven_user": raven_user}), frappe.session.user, enabled=_enabled())
    return None


def raven_user_for_bot(bot_name):
    if bot_name:
        mapping = _lookup({"raven_bot": bot_name})
        if mapping:
            return mapping.raven_user
    return None


def is_unavailable(raven_user, user):
    mapping = _lookup({"raven_user": raven_user})
    return bool(mapping and not _authorized_pair(mapping, user, enabled=_enabled()))


def managed_users(candidates):
    if not candidates or not frappe.db.table_exists(MAPPING):
        return set()
    return set(frappe.get_all(MAPPING, filters={"raven_user": ["in", sorted(candidates)]}, pluck="raven_user"))


def catalog_bindings(user):
    """Use one snapshot of each profile both for display and for Huf authorization."""
    if not frappe.db.table_exists(MAPPING):
        return
    enabled = _enabled() and _is_requester(user)
    for row in frappe.get_all(MAPPING, fields=_FIELDS):
        yield row, bool(_authorized_pair(row, user, enabled=enabled, requester_checked=True))


def unavailable_users(user):
    return {row.raven_user for row, allowed in catalog_bindings(user) if not allowed}


def is_legacy_bot(bot_name):
    mapping = _lookup({"raven_bot": bot_name})
    return bool(mapping and mapping.legacy)


def _register(agent_name, bot):
    return frappe.get_doc({
        "doctype": MAPPING,
        "agent": agent_name,
        "raven_bot": bot.name,
        "raven_user": bot.raven_user,
    }).insert(ignore_permissions=True)


def _insert_native_bot(name, description):
    from dinext_huf_raven.bridge import employee_context

    with employee_context("Administrator"):
        return frappe.get_doc({
            "doctype": "Raven Bot",
            "bot_name": name,
            "is_ai_bot": 0,
            "description": description,
        }).insert()


def _new_native_bot(agent):
    candidate = agent.name
    # Raven uses the same identifier for a Bot and its Raven User.
    if not (frappe.db.exists("Raven Bot", candidate)
            or frappe.db.exists("Raven Bot", {"bot_name": candidate})
            or frappe.db.exists("Raven User", candidate)):
        frappe.db.savepoint("dinext_ai_bot_insert")
        try:
            return _insert_native_bot(candidate, agent.description)
        except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
            # An ordinary bot or user may have claimed the name concurrently.
            frappe.db.rollback(save_point="dinext_ai_bot_insert")
    return _insert_native_bot("Huf-" + frappe.generate_hash(length=24), agent.description)


def _sync_profile(mapping, agent, enabled, *, refresh_catalog=False):
    bot, profile = _native_pair(mapping.raven_bot, mapping.raven_user)
    if not profile:
        return
    if agent:
        display = agent.agent_name or agent.name
        if bot.description != agent.description:
            bot.db_set("description", agent.description)
        values = {"full_name": display, "first_name": display, "enabled": int(enabled)}
    else:
        values = {"enabled": 0}
    if any(profile.get(key) != value for key, value in values.items()):
        profile.update(values).save(ignore_permissions=True)
    elif refresh_catalog:
        profile.notify_update()


def _sync_agent(agent, enabled, *, refresh_catalog=False):
    mapping = _lookup({"agent": agent.name}, for_update=True)
    active = enabled and _configured_for_chat(agent)
    if not mapping and active:
        mapping = _register(agent.name, _new_native_bot(agent))
    if mapping:
        _sync_profile(mapping, agent, active, refresh_catalog=refresh_catalog)
    return mapping


def reconcile(agent_name=None):
    """Update Raven after ordinary saves, archive and direct database updates."""
    if not frappe.db.table_exists(MAPPING):
        return
    enabled = _enabled()
    if agent_name:
        names = {agent_name}
    else:
        names = set(frappe.get_all(MAPPING, filters={"agent": ["is", "set"]}, pluck="agent"))
        if enabled:
            names.update(frappe.get_all("Agent", filters={"disabled": 0, "allow_chat": 1}, pluck="name"))
    for name in sorted(names):
        agent = _document("Agent", name, for_update=True)
        if agent:
            _sync_agent(agent, enabled)
        else:
            _retire(name)


def on_agent_update(doc, method=None):
    if (not (frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch)
            and frappe.db.table_exists(MAPPING)):
        _sync_agent(doc, _enabled(), refresh_catalog=True)


def _retire(agent_name):
    mapping = _lookup({"agent": agent_name}, for_update=True)
    if mapping:
        # Keep the Raven identity unavailable even if another Agent later takes the old name.
        frappe.db.set_value(MAPPING, mapping.name, "agent", None)
        _sync_profile(mapping, None, False)


def on_agent_trash(doc, method=None):
    _retire(doc.name)


def before_agent_rename(doc, method, old, new, merge):
    if merge:
        _retire(old)


def after_agent_rename(doc, method, old, new, merge):
    if not merge:
        mapping = _lookup({"agent": new}, for_update=True)
        if mapping:
            from dinext_huf_raven.raven_context import EVENT

            frappe.db.set_value(EVENT, {"agent": old, "raven_bot": mapping.raven_bot},
                                "agent", new, update_modified=False)
    reconcile(new)


def on_settings_update(doc, method=None):
    if doc.has_value_changed("enabled") and not frappe.flags.in_migrate:
        reconcile()
