"""Exercise bot lifecycle and per-requester routing on the localhost site."""

from unittest import TestCase
from unittest.mock import patch

import frappe
from raven.api.raven_message import send_message_with_attachments
from raven.api.threads import create_thread

from dinext_huf_raven import bridge, raven_context


def _insert(doctype, **fields):
    return frappe.get_doc({"doctype": doctype, **fields}).insert(ignore_permissions=True)


def _catalog():
    method = frappe.override_whitelisted_method("raven.api.raven_users.get_list")
    return {row.name for row in frappe.get_attr(method)()}


def _send(channel, text, bot=None):
    if bot:
        text = f'<span data-type="userMention" data-id="{bot.raven_user}">@{bot.bot_name}</span> ' + text
    return send_message_with_attachments(channel, content=f"<p>{text}</p>", send_silently=True)[-1]


def _event(source):
    return frappe.get_doc(raven_context.EVENT, {"source_message": source.name})


def _exercise(check):
    from dinext_huf_raven import bots

    tag = frappe.generate_hash(length=10)
    user_a, user_b = (f"qa-raven-bots-{tag}-{key}@example.invalid" for key in ("a", "b"))
    for user in (user_a, user_b):
        _insert("User", email=user, first_name="Raven QA", send_welcome_email=0,
                roles=[{"role": "Raven User"}, {"role": "Huf User"}])

    def bot_for(agent_name, user=user_a):
        with bridge.employee_context(user):
            return bots.bot_for_agent(agent_name)

    provider = _insert("AI Provider", provider_name=f"RavenQA{tag}", provider_brand="openai",
                       api_key="synthetic-tests-no-provider-call")
    model = _insert("AI Model", model_name=f"RavenQAModel{tag}", provider=provider.name, modalities="Text")

    def agent(label, users):
        return _insert("Agent", agent_name=label, agent_modality="Text", provider=provider.name, model=model.name,
                       instructions="Raven catalog test.", persist_conversation=1, allow_chat=0,
                       agent_color="#2563EB", allowed_users=[{"user": user} for user in users])

    legacy_bot = _insert("Raven Bot", bot_name=f"Legacy Raven {tag}", is_ai_bot=0)
    legacy = agent(f"Legacy Huf {tag}", (user_a, user_b))
    get_single = frappe.get_single

    def settings(doctype, *args, **kwargs):
        if doctype == "Dinext AI Settings":
            return frappe._dict(enabled=1, agent=legacy.name, raven_bot=legacy_bot.name)
        return get_single(doctype, *args, **kwargs)

    # Reproduce a main-site Agent save after loading the DocType, before running the versioned patch.
    with patch.object(frappe, "get_single", side_effect=settings), \
         patch.object(bots, "_prior_legacy_adoption", return_value=False, create=True):
        legacy.allow_chat = 1
        legacy.save()
    check.assertEqual(bot_for(legacy.name).name, legacy_bot.name)
    bots.adopt_legacy_pair(legacy.name, legacy_bot.name)
    legacy.allow_chat = 0
    legacy.save()
    check.assertIsNone(bot_for(legacy.name))
    legacy.allow_chat = 1
    legacy.save()
    check.assertEqual(bot_for(legacy.name).raven_user, legacy_bot.raven_user)

    ordinary = _insert("Raven Bot", bot_name=f"Shared title {tag}", is_ai_bot=0)
    second = agent(ordinary.bot_name, (user_a,))
    second.allow_chat = 1
    second.save()
    second_bot = bot_for(second.name)
    check.assertIsNotNone(second_bot)
    check.assertNotEqual(second_bot.raven_user, ordinary.raven_user)
    bots.reconcile(second.name)
    check.assertEqual(bot_for(second.name).name, second_bot.name)

    with bridge.employee_context(user_a):
        check.assertTrue({legacy_bot.raven_user, ordinary.raven_user, second_bot.raven_user, user_b} <= _catalog())
    with bridge.employee_context(user_b):
        check.assertIn(ordinary.raven_user, _catalog())
        check.assertNotIn(second_bot.raven_user, _catalog())
        check.assertFalse(frappe.get_list("Raven User", filters={"name": second_bot.raven_user}))
        direct = frappe.override_whitelisted_method("raven.api.raven_channel.create_direct_message_channel")
        with check.assertRaises(frappe.PermissionError):
            frappe.get_attr(direct)(second_bot.raven_user)
        check.assertIsNotNone(frappe.get_attr(direct)(ordinary.raven_user))

    with bridge.employee_context(user_a):
        workspace = _insert("Raven Workspace", workspace_name=f"Raven catalog {tag}", type="Private")
        for user in (user_b, legacy_bot.raven_user, second_bot.raven_user):
            _insert("Raven Workspace Member", workspace=workspace.name, user=user)
        room = _insert("Raven Channel", channel_name="catalog", workspace=workspace.name, type="Private")
        for user in (user_b, legacy_bot.raven_user, second_bot.raven_user):
            _insert("Raven Channel Member", channel_id=room.name, user_id=user)
        first_parent = _send(room.name, "First thread", legacy_bot)
        second_parent = _send(room.name, "Second thread", second_bot)
        first_thread = create_thread(first_parent.name)["thread_id"]
        second_thread = create_thread(second_parent.name)["thread_id"]
        first_event = _event(_send(first_thread, "Follow up"))
        second_event = _event(_send(second_thread, "Follow up"))
        check.assertEqual((first_event.agent, first_event.root_channel, first_event.dialog_id),
                          (legacy.name, room.name, "thread:" + first_thread))
        check.assertEqual((second_event.agent, second_event.root_channel, second_event.dialog_id),
                          (second.name, room.name, "thread:" + second_thread))
        second_dm = frappe.get_attr(direct)(second_bot.raven_user)
        direct_source = _send(second_dm, "Direct request")
        direct_event = _event(direct_source)
        check.assertEqual(direct_event.agent, second.name)
        ordinary_dm = frappe.get_attr(direct)(ordinary.raven_user)
        check.assertFalse(frappe.db.exists(raven_context.EVENT, {"source_message": _send(ordinary_dm, "Ordinary bot").name}))

    renamed = f"Renamed Huf {tag}"
    frappe.rename_doc("Agent", second.name, renamed)
    check.assertEqual(bot_for(renamed).raven_user, second_bot.raven_user)
    check.assertEqual(frappe.db.get_value("Raven User", second_bot.raven_user, "full_name"), renamed)
    check.assertEqual(_event(direct_source).agent, renamed)

    second = frappe.get_doc("Agent", renamed)
    second.set("allowed_users", [{"user": user_b}])
    second.save()
    with bridge.employee_context(user_a):
        check.assertNotIn(second_bot.raven_user, _catalog())
        check.assertFalse(frappe.db.exists(raven_context.EVENT, {"source_message": _send(second_dm, "Access revoked").name}))
        with check.assertRaises(frappe.PermissionError):
            raven_context.authorize_event(direct_event.reload())
    with bridge.employee_context(user_b):
        check.assertIn(second_bot.raven_user, _catalog())

    # Huf's archive API writes disabled directly, without Agent doc events.
    from huf.huf.doctype.agent.agent import archive_agent

    archive_agent(renamed)
    with bridge.employee_context(user_b):
        check.assertNotIn(second_bot.raven_user, _catalog())
    bots.reconcile(renamed)
    check.assertFalse(frappe.db.get_value("Raven User", second_bot.raven_user, "enabled"))
    second.reload()
    second.disabled = 0
    second.save()
    check.assertEqual(bot_for(renamed, user_b).raven_user, second_bot.raven_user)
    check.assertTrue(frappe.db.get_value("Raven User", second_bot.raven_user, "enabled"))
    frappe.delete_doc("Agent", renamed, ignore_permissions=True)
    check.assertFalse(frappe.db.get_value("Raven User", second_bot.raven_user, "enabled"))
    check.assertEqual(_event(direct_source).raven_bot, second_bot.name)
    replacement = agent(renamed, (user_b,))
    replacement.allow_chat = 1
    replacement.save()
    check.assertNotEqual(bot_for(renamed, user_b).raven_user, second_bot.raven_user)
    return {"legacy_adopted": True, "two_bots_two_threads": True, "rename_preserved": True,
            "permission_revoked": True, "archive_and_restore": True, "deleted_identity_retained": True}


def run():
    """Run against the primary localhost site and roll back synthetic records."""
    try:
        with patch.object(bridge, "_queue"):
            return _exercise(TestCase())
    finally:
        from raven.api.raven_users import get_users

        frappe.db.rollback()
        get_users.clear_cache()
