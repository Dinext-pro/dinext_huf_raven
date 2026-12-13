import unittest
from unittest.mock import Mock, patch

import frappe

from dinext_huf_raven import chat, reply_audio
from dinext_huf_raven.chat_scope import ChatScope


class TestRavenReplyAudio(unittest.TestCase):
    def setUp(self):
        self.conversation = frappe._dict(name="conversation", owner="employee", agent="agent")
        self.scope = ChatScope(
            channel=frappe._dict(name="dm", is_direct_message=1), user="employee",
            agent=frappe._dict(name="agent", tts_model="tts", tts_voice="nova"),
            bot=frappe._dict(raven_user="bot"),
        )
        self.reply = {"name": "reply", "role": "assistant", "content": "**Stored reply**"}
        self.history = self._patch(chat, "_visible_history", [self.reply])
        self._patch(chat, "_required_scope", self.scope)
        self.access_before = self._patch(chat, "conversation_for", self.conversation)
        self._patch(reply_audio, "for_channel", self.scope)
        self.access_after = self._patch(reply_audio, "conversation_for", self.conversation)
        self._patch(frappe, "db", Mock(), new=True)
        self._patch(frappe, "session", frappe._dict(user="employee"), new=True)
        self.config = {"voice": "nova"}
        self.resolve_config = self._patch(reply_audio.media, "_resolve_tts_config", self.config)
        self.speech = self._patch(reply_audio.media, "_generate_speech_bytes", (b"ID3-audio", "mp3"))
        translation = patch("dinext_huf_raven.raven_context._", side_effect=str)
        translation.start()
        self.addCleanup(translation.stop)

    def _patch(self, target, name, value=None, *, new=False):
        if new:
            patcher = patch.object(target, name, new=value)
        else:
            patcher = patch.object(target, name, return_value=value)
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def _speak(self, message="reply"):
        return chat.action(
            "dm", "speak_reply", bot_user="bot", conversation="conversation",
            payload={"message": message, "text": "untrusted client text"},
        )

    def test_uses_stored_reply_and_agent_voice_and_never_writes_audio(self):
        self.assertEqual(self._speak(), {"audio_base64": "SUQzLWF1ZGlv", "mime_type": "audio/mpeg"})
        self.speech.assert_called_once_with(self.config, "Stored reply", timeout=reply_audio.SPEECH_TIMEOUT)
        self.resolve_config.assert_called_once_with(self.scope.agent)
        self.access_before.assert_called_once_with(self.scope, "conversation")
        self.access_after.assert_called_once_with(self.scope, "conversation")
        self.assertEqual(frappe.db.mock_calls, [unittest.mock.call.rollback()])

    def test_refuses_a_shared_room_before_calling_the_provider(self):
        self.scope.channel.is_direct_message = 0
        with self.assertRaises(frappe.PermissionError):
            self._speak()
        self.speech.assert_not_called()

    def test_refuses_missing_hidden_or_user_message_before_tts(self):
        for message in ("missing", "hidden", "reply"):
            with self.subTest(message=message):
                self.reply["role"] = "user"
                with self.assertRaises(frappe.PermissionError):
                    self._speak(message)
        self.speech.assert_not_called()

    def test_refuses_audio_when_original_access_is_revoked_during_synthesis(self):
        self.access_after.side_effect = frappe.PermissionError
        with self.assertRaises(frappe.PermissionError):
            self._speak()
        self.speech.assert_called_once()
        frappe.db.rollback.assert_called_once_with()

    def test_refuses_audio_when_the_visible_reply_changes_during_synthesis(self):
        self.history.side_effect = [[self.reply], [{**self.reply, "content": "Changed"}]]
        with self.assertRaises(frappe.PermissionError):
            self._speak()
        self.speech.assert_called_once()

    def test_excludes_structured_question_contents_from_provider_input(self):
        self.reply["content"] += '\n\n```ask-user\n{"question": "Credentials", "fields": ["private"]}\n```'
        self._speak()
        self.speech.assert_called_once_with(self.config, "Stored reply", timeout=reply_audio.SPEECH_TIMEOUT)

    def test_empty_unconfigured_and_oversized_replies_keep_text_only(self):
        self.reply["content"] = "x" * (reply_audio.MAX_REPLY_CHARS + 1)
        self.assertEqual(self._speak(), {"available": False})
        self.reply["content"] = "   "
        self.assertEqual(self._speak(), {"available": False})
        self.reply["content"] = "Stored reply"
        self.scope.agent.tts_model = None
        self.assertEqual(self._speak(), {"available": False})
        self.speech.assert_not_called()

    def test_provider_failure_or_oversize_preserve_text_without_provider_details(self):
        with patch.object(frappe, "logger"):
            self.speech.side_effect = RuntimeError("private provider details")
            self.assertEqual(self._speak(), {"available": False})
        self.speech.side_effect = None
        self.speech.return_value = (b"x" * (reply_audio.MAX_AUDIO_BYTES + 1), "mp3")
        self.assertEqual(self._speak(), {"available": False})
