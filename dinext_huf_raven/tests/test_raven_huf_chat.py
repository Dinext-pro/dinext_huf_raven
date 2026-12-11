import unittest
from unittest.mock import patch

import frappe


class TestRavenHufChat(unittest.TestCase):
    def setUp(self):
        from dinext_huf_raven import chat_scope

        self.scope_api = chat_scope
        self.scope = chat_scope.ChatScope(
            channel=frappe._dict(name="room", is_direct_message=1),
            user="employee", agent=frappe._dict(name="agent"), bot=frappe._dict(name="bot", raven_user="bot-user"),
        )
        translate = patch("dinext_huf_raven.raven_context._", side_effect=str)
        translate.start()
        self.addCleanup(translate.stop)

    def test_conversation_from_another_employee_is_denied(self):
        conversation = frappe._dict(name="conversation", owner="other", agent="agent", status="Active")
        with patch.object(frappe, "get_doc", return_value=conversation):
            with self.assertRaises(frappe.PermissionError):
                self.scope_api.conversation_for(self.scope, conversation.name)

    def test_current_employee_cannot_select_another_agents_history(self):
        conversation = frappe._dict(name="conversation", owner="employee", agent="other", status="Active")
        with patch.object(frappe, "get_doc", return_value=conversation):
            with self.assertRaises(frappe.PermissionError):
                self.scope_api.conversation_for(self.scope, conversation.name)

    def test_conversation_remains_personal_in_a_shared_channel(self):
        self.scope.channel.is_direct_message = 0
        conversation = frappe._dict(name="conversation", owner="employee", agent="agent", status="Active")
        with patch.object(frappe, "get_doc", return_value=conversation), \
             patch.object(frappe, "get_all", return_value=[]), \
             patch.object(self.scope_api, "_parent", return_value=None):
            with self.assertRaises(frappe.PermissionError):
                self.scope_api.conversation_for(self.scope, conversation.name)

    def test_history_rechecks_erp_permissions_before_reuse(self):
        conversation = frappe._dict(name="conversation", owner="employee", agent="agent", status="Active")
        event = frappe._dict(name="event", requester_user="employee", channel_id="room", status="Delivered")
        with patch.object(frappe, "get_doc", side_effect=[conversation, event]), \
             patch.object(frappe, "get_all", return_value=["event"]), \
             patch.object(self.scope_api, "_parent", return_value=None), \
             patch.object(self.scope_api.bridge, "authorize_event") as authorize, \
             patch.object(self.scope_api.bridge, "_check_reads", side_effect=frappe.PermissionError):
            with self.assertRaises(frappe.PermissionError):
                self.scope_api.conversation_for(self.scope, conversation.name)
        authorize.assert_called_once_with(event)

    def test_pending_run_is_cancelled_before_worker_starts(self):
        from dinext_huf_raven import chat

        event = frappe._dict(name="event", status="Pending")
        db = unittest.mock.Mock()
        with patch.object(chat, "_owned_event", return_value=event), \
             patch.object(frappe, "get_doc", return_value=event), \
             patch.object(frappe, "db", new=db), \
             patch.object(chat, "_", side_effect=str), \
             patch.object(chat.bridge, "_run_record", return_value=None):
            self.assertEqual(chat._stop(self.scope, {"event": event.name}), {"status": "cancelled"})
        self.assertEqual(db.set_value.call_args.args[2]["status"], "Denied")

    def test_panel_keeps_visible_native_huf_agent_messages(self):
        from dinext_huf_raven import chat

        rows = [
            frappe._dict(name="question", conversation_index=1, visibility="user_visible", record_kind="message"),
            frappe._dict(name="answer", conversation_index=2, visibility="user_visible", record_kind="message"),
            frappe._dict(name="private", conversation_index=3, visibility="internal", record_kind="message"),
            frappe._dict(name="tool", conversation_index=4, visibility="user_visible", record_kind="tool_result"),
        ]
        history = [
            {"role": "user", "conversation_index": 1, "content": "Question"},
            {"role": "agent", "conversation_index": 2, "content": "Answer"},
            {"role": "agent", "conversation_index": 3, "content": "Private text"},
            {"role": "agent", "conversation_index": 4, "content": "Tool output"},
        ]
        with patch.object(frappe, "get_all", return_value=rows), \
             patch.object(chat.huf_chat, "get_history", return_value=history):
            visible = chat._visible_history("conversation")
        self.assertEqual([(row["name"], row["role"]) for row in visible],
                         [("question", "user"), ("answer", "assistant")])

    def test_realtime_session_can_start_without_an_existing_conversation(self):
        from dinext_huf_raven import chat

        with patch.object(chat.voice_api, "start_session", return_value={"session_id": "new"}) as start, \
             patch.object(frappe, "cache", return_value=unittest.mock.Mock()):
            self.assertEqual(chat._start_voice(self.scope, None), {"session_id": "new"})
        start.assert_called_once_with("agent", conversation_id=None)
