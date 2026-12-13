import unittest
from unittest.mock import Mock, patch

import frappe

from dinext_huf_raven import cards, delivery


class TestAssistantResultPrivacy(unittest.TestCase):
    def test_requester_only_result_posts_neutral_raven_message(self):
        event = frappe._dict(status="Ready", response="Private Huf response",
                             access_checks='{"requester_only": true}')
        route = frappe._dict(channel=frappe._dict(name="team"), bot=Mock())
        with patch.object(delivery, "_", side_effect=lambda text: text):
            delivery.publish(event, route, [])
        self.assertEqual(event.delivery_mode, "Card")
        route.bot.send_message.assert_called_once_with("team", text="<p>Assistant response</p>")

    def test_requester_only_result_keeps_response_out_of_another_members_card(self):
        event = frappe._dict(name="turn", requester_user="requester", response="Private Huf response",
                             access_checks='{"requester_only": true}')
        with patch.object(frappe, "session", frappe._dict(user="colleague")), \
             patch.object(cards, "_can_read_source"), patch.object(cards, "_action_rows", return_value=[]):
            self.assertEqual(cards._view(event)["text"], "")

    def test_raven_requires_confirmation_for_stock_erp_mutation(self):
        from dinext_huf_raven import bots

        agent = frappe._dict(agent_tool=[frappe._dict(tool="set_task")])
        tool = frappe._dict(types="Set Value", required_permission="write", requires_confirmation=0, is_outbound=0)
        db = Mock()
        db.get_value.return_value = tool
        with patch.object(frappe, "db", db):
            self.assertFalse(bots._tools_allow_raven(agent))
            tool.requires_confirmation = 1
            self.assertTrue(bots._tools_allow_raven(agent))
