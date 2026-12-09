"""Client selection and isolation of Huf conversations across Raven threads."""
import base64
import io
import unittest
import wave
from unittest.mock import Mock, patch

import frappe

from dinext_huf_raven import bridge, dictation, raven_context


class TestClientSelection(unittest.TestCase):
    def test_next_message_uses_reconfigured_raven_bot_even_if_dictation_is_unavailable(self):
        config = frappe._dict(enabled=1, enable_dictation=0, raven_bot="first", agent="agent")
        employee = "alice"
        channel = frappe._dict(name="room")
        agent = frappe._dict(name="agent", disabled=0)
        def get_doc(doctype, name):
            if doctype == "Raven Bot":
                return frappe._dict(name=name, raven_user=name)
            return channel if doctype == "Raven Channel" else agent
        def mention(name):
            return frappe._dict(name="request", owner=employee, channel_id="room", message_type="Text",
                                mentions=[frappe._dict(user=name)], has_permission=lambda *a, **kw: True,
                                text=f'<span data-type="userMention" data-id="{name}">@bot</span>')
        with patch.object(frappe, "session", frappe._dict(user=employee)), patch.object(frappe, "db", Mock()), \
             patch.object(frappe, "get_doc", side_effect=get_doc), patch.object(raven_context, "check_channel"), \
             patch.object(raven_context, "_", side_effect=lambda value: value), \
             patch("huf.ai.agent.access.resolve_run_identity_and_authorize",
                   return_value=frappe._dict(authorized=True, run_as_user=employee)):
            self.assertEqual(raven_context.route_message(mention("first"), config).bot.name, "first")
            config.raven_bot = "second"
            with self.assertRaises(frappe.PermissionError):
                raven_context.route_message(mention("first"), config)
            self.assertEqual(raven_context.route_message(mention("second"), config).bot.name, "second")

    def test_next_dictation_uses_new_agent_and_its_current_speech_model(self):
        from huf.ai import audio_service
        audio = io.BytesIO()
        with wave.open(audio, "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x00\x00" * 16000)
        encoded_audio = base64.b64encode(audio.getvalue()).decode("ascii")
        cfg = frappe._dict(enabled=1, enable_dictation=1, agent="chat", dictation_agent="first")
        first = frappe._dict(name="first", stt_model="first model", provider="chat")
        second = frappe._dict(name="second", stt_model="second model", provider="chat")
        models = {"first model":"openai/whisper-1", "second model":"openai/customer-stt"}
        def get_doc(doctype, name):
            if doctype == "Agent":
                return first if name == "first" else second
            if doctype == "AI Model":
                return frappe._dict(model_name=models[name], provider="speech")
            return frappe._dict(provider_name="speech", get_password=lambda field: "synthetic-test-key")
        with patch.object(frappe, "session", frappe._dict(user="alice")), patch.object(frappe, "get_single", return_value=cfg), \
             patch.object(frappe, "get_doc", side_effect=get_doc), patch.object(dictation, "_employee", return_value="alice"), \
             patch.object(dictation, "_check_channel"), patch.object(dictation, "resolve_run_identity_and_authorize",
                return_value=frappe._dict(authorized=True, run_as_user="alice")), \
             patch.object(audio_service, "_call_stt_provider", return_value="text") as transcribe:
            for agent, name in ((first, "first model"), (second, "second model")):
                cfg.dictation_agent = agent.name
                self.assertEqual(dictation.transcribe("room", "audio.wav", encoded_audio), {"text": "text"})
                self.assertEqual(transcribe.call_args.kwargs["normalized_model"], models[name])

    def test_interleaved_employees_and_threads_never_reuse_other_private_history(self):
        threads = ("thread:one", "thread:two")
        events = [frappe._dict(name=f"{actor}-{thread}", requester_user=actor, root_channel="room",
                                    dialog_id=thread, raven_bot="bot", agent="agent", status="Delivered")
                  for actor in ("alice", "bob") for thread in threads]
        local = frappe._dict(site="localhost")
        for current in events:
            for previous in events:
                conversation = frappe._dict(owner=previous.requester_user, agent="agent", channel="raven",
                                            is_active=1, execution_host="server", name="history")
                with patch.object(frappe, "get_all", return_value=[previous.name]), patch.object(frappe, "local", local), \
                     patch.object(frappe, "get_doc", return_value=previous), patch.object(bridge, "authorize_event"), \
                     patch.object(bridge, "_check_reads") as recheck:
                    self.assertEqual(bridge._conversation_is_current(current, conversation), current == previous)
                    if current != previous:
                        recheck.assert_not_called()
                    else:
                        recheck.side_effect = frappe.PermissionError
                        self.assertFalse(bridge._conversation_is_current(current, conversation))
