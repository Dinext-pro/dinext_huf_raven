import unittest
from unittest.mock import Mock, patch

import frappe

from dinext_huf_raven import bots, bridge, raven_context


class TestBotVoiceRouting(unittest.TestCase):
    def test_bot_dm_accepts_the_employees_voice_message(self):
        user, peer = "qa@example.invalid", "huf-bot"
        message = frappe._dict(owner=user, name="note", message_type="Voice", channel_id="dm",
                               has_permission=Mock(return_value=True))
        channel = frappe._dict(name="dm", is_direct_message=1, dm_user_1=user, dm_user_2=peer,
                               has_permission=Mock(return_value=True))
        agent, bot = frappe._dict(name="huf-agent"), frappe._dict(name=peer, raven_user=peer)
        with patch.object(frappe, "session", frappe._dict(user=user)), \
             patch.object(frappe, "get_doc", return_value=channel), \
             patch.object(bots, "binding_for_raven_user", side_effect=lambda name: (agent, bot) if name == peer else None), \
             patch.object(raven_context, "member_ids", return_value={user, peer}), \
             patch.object(raven_context, "_", side_effect=lambda text: text):
            self.assertEqual(raven_context.route_message(message, frappe._dict(enabled=1)).agent, agent)

    def test_voice_follows_a_bound_assistant_thread(self):
        user, peer = "qa@example.invalid", "huf-bot"
        message = frappe._dict(owner=user, name="note", message_type="Voice", channel_id="thread",
                               has_permission=Mock(return_value=True))
        channel = frappe._dict(name="thread", is_thread=1)
        root = frappe._dict(name="group")
        origin = frappe._dict(name="thread")
        agent, bot = frappe._dict(name="huf-agent"), frappe._dict(name=peer, raven_user=peer)
        with patch.object(frappe, "session", frappe._dict(user=user)), \
             patch.object(frappe, "get_doc", return_value=channel), \
             patch.object(raven_context, "_thread_root", return_value=(origin, root)), \
             patch.object(raven_context, "_thread_assistant", return_value=peer), \
             patch.object(bots, "binding_for_raven_user", side_effect=lambda name: (agent, bot) if name == peer else None), \
             patch.object(raven_context, "check_channel"), \
             patch.object(raven_context, "_", side_effect=lambda text: text):
            route = raven_context.route_message(message, frappe._dict(enabled=1))
        self.assertEqual((route.agent.name, route.root_channel, route.dialog_id),
                         ("huf-agent", "group", "thread:thread"))

    def test_voice_in_fresh_group_message_cannot_start_a_run(self):
        user, peer = "qa@example.invalid", "huf-bot"
        message = frappe._dict(owner=user, name="note", message_type="Voice", channel_id="group",
                               text='<span data-type="userMention" data-id="huf-bot">@Huf</span>',
                               mentions=[frappe._dict(user=peer)], has_permission=Mock(return_value=True))
        channel = frappe._dict(name="group")
        agent, bot = frappe._dict(name="huf-agent"), frappe._dict(name=peer, raven_user=peer)
        with patch.object(frappe, "session", frappe._dict(user=user)), \
             patch.object(frappe, "get_doc", return_value=channel), \
             patch.object(bots, "managed_users", return_value={peer}), \
             patch.object(bots, "binding_for_raven_user", side_effect=lambda name: (agent, bot) if name == peer else None), \
             patch.object(raven_context, "check_channel"), \
             patch.object(raven_context, "_", side_effect=lambda text: text):
            with self.assertRaises(frappe.PermissionError):
                raven_context.route_message(message, frappe._dict(enabled=1))

    def test_prompt_uses_transcript_with_prior_context(self):
        route = frappe._dict(message=frappe._dict(content=""), files=[],
                             context_messages=[frappe._dict(content="Earlier turn")])
        with patch.object(bridge, "_", side_effect=lambda text: text):
            result = bridge._prompt(route, "Recognized request")
        self.assertIn("Earlier turn", result)
        self.assertTrue(result.endswith("Recognized request"))

    def test_dm_run_prefers_the_validated_selected_conversation(self):
        from dinext_huf_raven import chat_scope

        event = frappe._dict(name="turn", agent="huf-agent", requester_user="employee")
        selected = frappe._dict(name="selected-fork")
        db = Mock()
        db.get_value.return_value = None
        with patch.object(frappe, "db", db), \
             patch.object(chat_scope, "selected_for_event", return_value=selected), \
             patch("huf.ai.conversation_manager.ConversationManager") as manager:
            self.assertIs(bridge._conversation(event), selected)
        manager.assert_not_called()

    def test_streaming_is_limited_to_a_configured_bot_dm(self):
        from dinext_huf_raven import chat_stream

        event = frappe._dict(name="event", agent="huf-agent")
        conversation = frappe._dict(name="turn", external_id="bound-identity")
        route = frappe._dict(direct=True, channel=frappe._dict(is_direct_message=1),
                             agent=frappe._dict(run_immediately=1), message=frappe._dict(content=""),
                             files=[], context_messages=[])
        with patch.object(bridge, "_run_key", return_value="stable-key"), \
             patch.object(chat_stream, "run") as stream, \
             patch("huf.ai.agent.integration.run_agent_sync") as sync:
            bridge._run_huf(event, route, conversation, "Recognized request")
            route.channel.is_direct_message = 0
            bridge._run_huf(event, route, conversation, "Recognized request")
        stream.assert_called_once()
        sync.assert_called_once()
        self.assertEqual(stream.call_args.args[1]["client_idempotency_key"], "stable-key")
        self.assertEqual(sync.call_args.kwargs["prompt"], "Recognized request")
        self.assertTrue(sync.call_args.kwargs["now"])
