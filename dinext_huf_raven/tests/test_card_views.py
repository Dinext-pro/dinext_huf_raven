import json
import unittest
from unittest.mock import Mock, patch

import frappe

from dinext_huf_raven import business, cards, delivery, raven_context


class TestCardViews(unittest.TestCase):
    def setUp(self):
        self.event = frappe._dict(name="turn", source_message="source", requester_user="alice", status="Delivered",
                                 reply_message="receipt", delivery_mode="Card", response="CONFIDENTIAL",
                                 source_parts="[]", access_checks="{}", huf_conversation=None)
        self.patch(frappe, "flags", frappe._dict())
        self.patch(frappe, "local", frappe._dict(flags=frappe._dict(in_test=False)))
        self.patch(frappe, "session", frappe._dict(user="reader"))
        self.patch(cards, "bound_event", return_value=self.event)
        self.source = self.patch(cards, "_can_read_source")
        self.patch(cards, "_action_rows", return_value=[])
        self.patch(raven_context, "_", side_effect=lambda value: value)

    def patch(self, obj, name, *args, **kwargs):
        context = patch.object(obj, name, *args, **kwargs)
        value = context.start()
        self.addCleanup(context.stop)
        return value

    def test_same_receipt_reflects_current_field_access_and_later_revocation(self):
        row = frappe._dict(name="T", subject="Allowed", description="CONFIDENTIAL")
        params = {"doctype": "Task", "name": "T"}
        records = business.record_sources("get_document", params, {"document": dict(row)})
        self.event.access_checks = json.dumps({"reads": [{"operation": "get_document", "parameters": params,
            "fingerprint": "original", "records": records}]})
        check = self.patch(business, "recheck_disclosure", return_value=True)
        access = self.patch(cards, "checked_doc", return_value=row)
        self.patch(cards, "visible_fields", return_value={"subject": frappe._dict(fieldtype="Data")})
        full = cards.get_message_card("receipt")
        self.assertEqual(full["text"], "")
        self.assertEqual(full["records"][0]["fields"]["subject"], "Allowed")
        check.return_value = False
        partial = cards.get_message_card("receipt")
        self.assertNotIn("CONFIDENTIAL", json.dumps(partial))
        self.assertEqual(partial["records"][0]["fields"], {"name": "T", "subject": "Allowed"})
        access.side_effect = frappe.PermissionError
        self.assertEqual(cards.get_message_card("receipt")["records"], [])

    def test_card_without_authoritative_result_keeps_the_explanation(self):
        self.event.access_checks = '{"reads":[{"operation":"get_pending_approvals"}]}'
        self.patch(business, "recheck_disclosure", return_value=True)

        self.assertEqual(cards.get_message_card("receipt")["text"], self.event.response)

    def test_revocation_on_an_earlier_turn_hides_free_text_on_reopen(self):
        earlier = frappe._dict(self.event, name="previous", access_checks='{"reads":[{"operation":"get_document"}]}')
        self.patch(cards, "_turns", return_value=[earlier, self.event])
        self.patch(business, "recheck_disclosure", return_value=False)
        self.assertEqual(cards.get_message_card("receipt")["text"], "")
        self.source.side_effect = frappe.PermissionError
        self.assertEqual(cards.get_message_card("receipt")["files"], [])

    def test_old_download_link_is_checked_again_and_raw_file_is_private(self):
        self.event.response = "[Open chart](data:image/png;base64,bogus)"
        self.event.access_checks = '{"artifacts":["file"],"reads":[{"operation":"list_documents"}]}'
        check = self.patch(business, "recheck_disclosure", return_value=True)
        file = frappe._dict(name="file", file_name="chart.png", attached_to_doctype=raven_context.EVENT)
        self.patch(cards, "_artifact", return_value=file)
        view = cards.get_message_card("receipt")
        self.assertEqual(view["text"], "")
        self.assertEqual(view["files"], [
            {"name": "chart.png", "url": "/api/method/dinext_huf_raven.cards.download?message_id=receipt&file_id=file"},
        ])
        check.return_value = False
        with self.assertRaises(frappe.PermissionError):
            cards.download("receipt", "file")
        self.assertIs(cards.file_permission(file, ptype="read", user="alice"), False)

    def test_only_neutral_text_enters_shared_message_storage(self):
        self.event.access_checks = '{"reads":[{"operation":"get_document"}]}'
        bot = Mock()
        route = frappe._dict(bot=bot, channel=frappe._dict(name="project"))
        self.patch(delivery, "_", side_effect=lambda value: value)
        delivery.publish(self.event, route, [])
        self.assertEqual(bot.send_message.call_args.args, ("project",))
        self.assertNotIn("CONFIDENTIAL", bot.send_message.call_args.kwargs["text"])
        self.assertEqual(self.event.delivery_mode, "Card")

    def test_archive_while_preparing_delivery_prevents_the_final_send(self):
        self.event.status = "Ready"
        self.event.reply_message = None
        self.patch(frappe, "db", Mock())
        self.patch(frappe, "get_doc", return_value=self.event)
        from contextlib import nullcontext
        self.patch(delivery.bridge, "employee_context", return_value=nullcontext())
        self.patch(delivery, "authorize_event", return_value=Mock())
        self.patch(delivery.bridge, "check_disclosure", return_value=[])
        real_send = self.patch(delivery, "publish", return_value=("reply", None))
        self.patch(delivery, "lock_destination", side_effect=frappe.PermissionError, create=True)
        delivery.deliver_event("turn")
        real_send.assert_not_called()
