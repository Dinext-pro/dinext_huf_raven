import unittest
from unittest.mock import patch

import frappe


class TestDictation(unittest.TestCase):
    def setUp(self):
        translations = patch("dinext_huf_raven.raven_context._", side_effect=lambda value: value)
        translations.start()
        self.addCleanup(translations.stop)

    def test_raven_members_dictate_using_site_agent(self):
        from dinext_huf_raven import dictation
        config = frappe._dict(enabled=1, enable_dictation=1, agent="chat", dictation_agent="speech")
        with patch.object(frappe, "get_single", return_value=config), \
             patch.object(dictation, "_employee", return_value="member"), \
             patch.object(dictation, "_check_channel"), \
             patch.object(dictation, "_agent", return_value=frappe._dict(name="speech")), \
             patch("huf.ai.audio_service.transcribe_dictation", return_value={"text": "Привет"}) as recognize:
            self.assertTrue(dictation.settings()["enabled"])
            self.assertEqual(dictation.transcribe("channel", "voice.wav", "data"), {"text": "Привет"})
            self.assertEqual(recognize.call_args.kwargs["agent_name"], "speech")
            config.enable_dictation = 0
            self.assertFalse(dictation.settings()["enabled"])
            with self.assertRaises(frappe.PermissionError):
                dictation.transcribe("channel", "voice.wav", "data")
            recognize.assert_called_once()

    def test_ineligible_users_can_check_settings_but_cannot_transcribe(self):
        from dinext_huf_raven import dictation

        for user in ("Administrator", "without-raven-profile@example.invalid"):
            with self.subTest(user=user), \
                 patch.object(frappe, "session", new=frappe._dict(user=user)), \
                 patch.object(frappe, "db", new=frappe._dict(exists=lambda *args: False)):
                self.assertFalse(dictation.settings()["enabled"])
                with self.assertRaises(frappe.PermissionError):
                    dictation.transcribe("channel", "voice.wav", "data")

    def test_access_is_checked_again_after_provider_returns(self):
        from dinext_huf_raven import dictation
        config = frappe._dict(enabled=1, enable_dictation=1, agent="chat")
        with patch.object(frappe, "get_single", return_value=config), \
             patch.object(dictation, "_employee", return_value="member"), \
             patch.object(dictation, "_check_channel", side_effect=[None, frappe.PermissionError]), \
             patch.object(dictation, "_agent", return_value=frappe._dict(name="chat")), \
             patch("huf.ai.audio_service.transcribe_dictation", return_value={"text": "Частный текст"}):
            with self.assertRaises(frappe.PermissionError):
                dictation.transcribe("channel", "voice.wav", "data")
