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
