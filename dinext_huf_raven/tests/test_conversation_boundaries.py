"""Regression coverage for durable ingress, safe status messages, and protected documents."""
import unittest
from unittest.mock import Mock, patch

import frappe
from redis.exceptions import RedisError

from dinext_huf_raven import bridge, cards, delivery, raven_context


class TestConversationBoundaries(unittest.TestCase):
    def test_commit_callback_absorbs_queue_outage_after_saved_message(self):
        db = Mock()
        with patch.object(frappe, "db", db), patch.object(frappe, "enqueue", side_effect=RedisError) as enqueue, \
             patch.object(frappe, "logger"):
            bridge.enqueue_processing("turn")
            enqueue.assert_not_called()
            callback, = db.after_commit.add.call_args.args
            callback()
            enqueue.assert_called_once()
            self.assertEqual(enqueue.call_args.kwargs["queue"], "long")

    def test_failed_sensitive_run_only_publishes_fixed_status(self):
        bot = Mock()
        route = frappe._dict(bot=bot, channel=frappe._dict(name="room"))
        for status, label in (("Failed", "The assistant could not complete this request."),
                              ("Uncertain", "The request needs review before it can be repeated.")):
            event = frappe._dict(status=status, access_checks='{"reads":[{}]}', response="secret")
            with patch.object(delivery, "_", side_effect=lambda value: value):
                delivery.publish(event, route, [])
            self.assertEqual(event.delivery_mode, "Text")
            bot.send_message.assert_called_with("room", text="<p>" + label + "</p>")

    def test_linked_thread_parent_requires_current_erp_access(self):
        parent = frappe._dict(name="root", content="project", link_doctype="Task", link_document="T")
        message = frappe._dict(name="source", message_type="Text")
        route = raven_context.Route(message, frappe._dict(name="thread"), "room", "dialog",
                                   frappe._dict(name="bot"), frappe._dict(name="agent"), False,
                                   context_messages=[parent])
        event = frappe._dict(requester_user="member", channel_id="thread", root_channel="room",
                            agent="agent", raven_bot="bot", source_message="source", dialog_id="dialog")
        private = Mock()
        private.check_permission.side_effect = frappe.PermissionError
        with patch.object(frappe, "session", frappe._dict(user="member")), patch.object(frappe, "get_single"), \
             patch.object(frappe, "get_doc", side_effect=[message, private]), \
             patch.object(raven_context, "route_message", return_value=route):
            with self.assertRaises(frappe.PermissionError):
                raven_context.authorize_event(event)
        digest = raven_context.source_digest(route)
        parent.link_document = "another"
        self.assertNotEqual(digest, raven_context.source_digest(route))

    def test_generation_stores_bytes_in_managed_event_attachment(self):
        from frappe.core.doctype.file import file as storage
        doc = frappe._dict(name="artifact", file_name="report.csv")
        with patch.object(bridge, "current_event", return_value=frappe._dict(name="turn")), \
             patch.object(bridge, "_append_check") as record, \
             patch.object(storage, "insert_managed_file", return_value=doc) as insert:
            self.assertIs(bridge.add_artifact("report.csv", b"data"), doc)
        insert.assert_called_once_with(filename="report.csv", content=b"data",
                                       attached_to_doctype=raven_context.EVENT, attached_to_name="turn")
        record.assert_called_once_with("artifacts", "artifact")

    def test_event_file_metadata_is_immutable_via_generic_file_permissions(self):
        doc = frappe._dict(attached_to_doctype=raven_context.EVENT)
        for permission in ("read", "write", "delete", "share"):
            self.assertIs(cards.file_permission(doc, ptype=permission), False)
