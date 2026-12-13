import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch

import frappe


class TestVoiceTranscription(unittest.TestCase):
    def setUp(self):
        from dinext_huf_raven import voice

        self.voice = voice
        translate = patch("dinext_huf_raven.raven_context._", side_effect=str)
        translate.start()
        self.addCleanup(translate.stop)

    def test_reply_is_one_ordinary_text_linked_to_the_audio(self):
        message = frappe._dict(name="voice-1", channel_id="room")
        bot = frappe._dict(raven_user="agent-bot")
        reply = Mock(name="reply")
        reply.name = "text-1"
        with patch.object(frappe, "get_doc", return_value=reply) as get_doc:
            self.assertEqual(self.voice._publish(message, bot, "5 < 7\nПривет"), "text-1")
        values = get_doc.call_args.args[0]
        self.assertEqual(values["channel_id"], "room")
        self.assertEqual(values["message_type"], "Text")
        self.assertEqual(values["linked_message"], "voice-1")
        self.assertEqual(values["json"], {"voice_transcript": "voice-1"})
        self.assertTrue(values["is_reply"])
        self.assertTrue(values["is_bot_message"])
        self.assertIn("5 &lt; 7<br>Привет", values["text"])

    def test_published_job_key_belongs_to_the_message_not_the_viewer(self):
        key = self.voice._job_key("voice-1", None, "room", "first")
        self.assertEqual(key, self.voice._job_key("voice-1", None, "room", "second"))
        self.assertNotEqual(key, self.voice._job_key("voice-2", None, "room", "first"))

    def test_draft_job_key_is_scoped_to_the_owner_and_room(self):
        key = self.voice._job_key(None, "file-1", "room", "first")
        self.assertNotEqual(key, self.voice._job_key(None, "file-1", "room", "second"))
        self.assertNotEqual(key, self.voice._job_key(None, "file-1", "other", "first"))

    def test_worker_rechecks_permission_after_recognition(self):
        job = frappe._dict(name="job", status="Pending", requester="employee", message_id="voice-1",
                           channel_id="room", file_id="file-1", agent="speech", model="model", language="ru", modified="version")
        message = frappe._dict(name="voice-1", channel_id="room")
        file_doc = Mock(name="audio")
        file_doc.name = "file-1"
        file_doc.file_name = "note.ogg"
        file_doc.get_content.return_value = b"audio"
        agent = frappe._dict(name="speech", stt_model="model")
        with patch.object(self.voice, "_get", return_value=job), \
             patch.object(self.voice.bridge, "employee_context", return_value=nullcontext()), \
             patch.object(self.voice.dictation, "_employee", return_value="employee"), \
             patch.object(self.voice, "_target", side_effect=[(message, file_doc), frappe.PermissionError]), \
             patch.object(self.voice, "_speech_agent", return_value=agent), \
             patch.object(self.voice, "_recognize", return_value="Привет") as recognize, \
             patch.object(self.voice, "_publish") as publish, \
             patch.object(self.voice, "_update") as update, \
             patch.object(frappe, "logger"):
            self.voice.run(job.name)
        recognize.assert_called_once()
        publish.assert_not_called()
        self.assertEqual(update.call_args.kwargs["status"], "Failed")

    def test_repeat_delivery_does_not_repeat_recognition(self):
        job = frappe._dict(name="job", status="Done", requester="employee", message_id="voice-1")
        with patch.object(self.voice, "_get", return_value=job), \
             patch.object(self.voice, "_recognize") as recognize:
            self.voice.run(job.name)
        recognize.assert_not_called()

    def test_invalid_cross_room_request_is_rejected_before_queueing(self):
        with patch.object(self.voice.dictation, "_employee", return_value="employee"), \
             patch.object(self.voice, "_target", side_effect=frappe.PermissionError), \
             patch.object(self.voice, "_enqueue") as enqueue:
            with self.assertRaises(frappe.PermissionError):
                self.voice.start("different-room", message_id="voice-1")
        enqueue.assert_not_called()
