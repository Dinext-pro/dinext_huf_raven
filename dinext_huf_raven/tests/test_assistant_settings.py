import unittest
from unittest.mock import Mock, patch

import frappe

from dinext_huf_raven import bots, dms_scope, dms_settings, voice
from dinext_huf_raven.dinext_huf_raven.doctype.dinext_ai_settings import dinext_ai_settings


class TestSpeechSettings(unittest.TestCase):
    def setUp(self):
        for target, kwargs in [
            ("frappe.session", {"new": frappe._dict(user="employee")}),
            ("dinext_huf_raven.raven_context._", {"side_effect": str}),
        ]:
            context = patch(target, **kwargs)
            context.start()
            self.addCleanup(context.stop)

    def test_addressed_voice_uses_own_model_then_the_dictation_agent(self):
        config = frappe._dict(enabled=1, enable_dictation=1, dictation_agent="speech")
        speech = frappe._dict(name="speech", stt_model="shared-model")
        addressed = frappe._dict(name="addressed", stt_model="own-model")
        identity = frappe._dict(authorized=True, run_as_user="employee")
        for model, expected in (("own-model", addressed), (None, speech)):
            with self.subTest(model=model), \
                 patch.object(frappe, "get_single", return_value=config), \
                 patch.object(frappe, "get_doc", side_effect=lambda dt, name: {"speech": speech, "addressed": addressed}[name]), \
                 patch.object(voice.dictation, "resolve_run_identity_and_authorize", return_value=identity):
                addressed.stt_model = model
                self.assertIs(voice._speech_for_event(frappe._dict(agent=addressed.name)), expected)

    def test_draft_requires_explicit_speech_agent(self):
        config = frappe._dict(enabled=1, enable_dictation=1, agent="previous-chat-agent")
        with patch.object(frappe, "get_doc") as lookup:
            with self.assertRaises(frappe.PermissionError):
                voice.dictation._agent(config)
        lookup.assert_not_called()

    def test_own_bot_takes_precedence_and_its_acl_is_enforced(self):
        config = frappe._dict(enabled=1, transcription_author="fallback")
        bot = frappe._dict(name="own")
        agent = frappe._dict(name="speech")
        with patch.object(bots, "_is_requester", return_value=True), \
             patch.object(bots, "active_pair", return_value=(agent, bot)) as lookup, \
             patch.object(bots, "_can_run", side_effect=[True, False]) as authorize:
            self.assertIs(bots.transcription_bot(config, "speech"), bot)
            self.assertIsNone(bots.transcription_bot(config, "speech"))
        self.assertEqual([call.args[0] for call in lookup.call_args_list], [{"agent": "speech"}] * 2)
        authorize.assert_called_with(agent, "employee")

    def test_selected_author_is_checked_when_speech_agent_has_no_bot(self):
        config = frappe._dict(enabled=1, transcription_author="fallback")
        agent, bot = frappe._dict(name="chat"), frappe._dict(name="fallback")
        with patch.object(bots, "_is_requester", return_value=True), \
             patch.object(bots, "active_pair", side_effect=[None, (agent, bot), None, None]) as lookup, \
             patch.object(bots, "_can_run", return_value=True) as authorize:
            self.assertIs(bots.transcription_bot(config, "speech"), bot)
            self.assertIsNone(bots.transcription_bot(config, "speech"))
        self.assertEqual(lookup.call_args.args[0], {"raven_bot": "fallback"})
        authorize.assert_called_once_with(agent, "employee")

    def test_form_exposes_author_options_only_for_an_agent_without_own_bot(self):
        settings = Mock()
        with patch.object(frappe.local, "flags", frappe._dict(in_test=True), create=True), \
             patch.object(frappe, "get_single", return_value=settings), \
             patch.object(bots, "active_pair", side_effect=[("agent", "bot"), None]), \
             patch.object(bots, "active_bot_names", return_value=["managed"]) as authors:
            self.assertEqual(dinext_ai_settings.transcription_options("chat"), {"show_author": False})
            self.assertEqual(dinext_ai_settings.transcription_options("speech"), {
                "show_author": True, "authors": ["managed"],
            })
        settings.check_permission.assert_called_with("read")
        authors.assert_called_once()


class TestDocumentManagementSettings(unittest.TestCase):
    def test_scope_read_uses_only_the_new_table_and_requested_agent(self):
        meta = Mock()
        meta.has_field.return_value = True
        rows = [frappe._dict(agent="assistant", company="A", category="Contracts"),
                frappe._dict(agent="assistant", company="B", category="Policies")]
        with patch.object(dms_settings, "available", return_value=True), \
             patch.object(frappe, "get_meta", return_value=meta), \
             patch.object(frappe, "get_all", return_value=rows) as get_rows:
            scopes = dms_scope.rules("assistant")
        self.assertEqual(get_rows.call_args.kwargs["filters"], {
            "parent": "Document Management Settings",
            "parenttype": "Document Management Settings",
            "parentfield": "custom_dinext_raven_dms_scopes",
            "agent": "assistant",
        })
        self.assertTrue(any(dms_scope.matches(row, "A", "Contracts") for row in scopes))
        self.assertTrue(any(dms_scope.matches(row, "B", "Policies") for row in scopes))
        self.assertFalse(any(dms_scope.matches(row, "A", "Policies") for row in scopes))

    def test_missing_optional_app_never_creates_fields_or_reads_scopes(self):
        with patch.object(frappe, "get_installed_apps", return_value=["frappe", "dinext_huf_raven"]), \
             patch.object(frappe, "get_all") as get_rows:
            self.assertFalse(dms_settings.available())
            self.assertIsNone(dms_settings.configure())
            with self.assertRaises(frappe.PermissionError):
                dms_scope.rules("assistant")
        get_rows.assert_not_called()
