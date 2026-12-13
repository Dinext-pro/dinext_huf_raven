import unittest
from unittest.mock import Mock, call, patch

import frappe

from dinext_huf_raven import bridge, provenance


class TestRavenConversationProvenance(unittest.TestCase):
    def setUp(self):
        self.conversations = {
            "raven": frappe._dict(doctype="Agent Conversation", name="raven", channel="raven", owner="alice",
                                  agent="assistant", status="Active", execution_host="server"),
            "fork": frappe._dict(doctype="Agent Conversation", name="fork", channel="web", owner="alice",
                                 agent="assistant", status="Active", execution_host="server"),
            "web": frappe._dict(doctype="Agent Conversation", name="web", channel="web", owner="alice",
                                agent="assistant", status="Active", execution_host="server"),
        }
        self.events = {
            "event": frappe._dict(doctype="Dinext AI Event", name="event", huf_conversation="raven",
                                  requester_user="alice", agent="assistant", status="Running"),
        }
        self.forks = {"fork": frappe._dict(name="fork", conversation="fork", parent_conversation="raven")}
        self.documents = {
            "Agent Conversation": self.conversations,
            "Dinext AI Event": self.events,
            "Dinext Chat Fork": self.forks,
            "Agent Run": {"run": frappe._dict(doctype="Agent Run", name="run", conversation="raven")},
            "Agent Message": {"message": frappe._dict(doctype="Agent Message", name="message", agent_run="run")},
            "Artifact": {"artifact": frappe._dict(doctype="Artifact", name="artifact", message="message")},
        }
        self.flags = frappe._dict()
        db = Mock()
        db.table_exists.side_effect = self.documents.__contains__
        db.get_value.side_effect = self._value
        db.exists.side_effect = lambda dt, key: self._value(dt, key, "name")
        self.enterContext(patch.object(frappe, "db", db))
        self.enterContext(patch.object(frappe, "session", frappe._dict(user="alice")))
        self.enterContext(patch.object(frappe, "flags", self.flags))
        self.enterContext(patch.object(frappe, "get_doc", side_effect=self._doc))
        self.enterContext(patch.object(frappe, "get_all", side_effect=self._list))
        self.enterContext(patch("dinext_huf_raven.raven_context._", side_effect=lambda string: string))

    def _rows(self, doctype, key):
        rows = self.documents.get(doctype, {})
        if isinstance(key, dict):
            return [doc for doc in rows.values() if all(doc.get(k) == v for k, v in key.items())]
        return [rows[key]] if key in rows else []

    def _value(self, doctype, key, field="name", as_dict=False, **kwargs):
        rows = self._rows(doctype, key)
        if not rows:
            return None
        row = rows[0]
        if as_dict:
            return frappe._dict({name: row.get(name) for name in field})
        return row.get(field)

    def _list(self, doctype, filters=None, pluck=None, **kwargs):
        rows = self._rows(doctype, filters or {})
        return [row.get(pluck) for row in rows] if pluck else rows

    def _doc(self, doctype, name, **kwargs):
        rows = self._rows(doctype, name)
        if not rows:
            raise frappe.DoesNotExistError
        return rows[0]

    def test_site_labels_events_and_fork_children_identify_protected_conversations(self):
        self.assertTrue(provenance.protected_conversation("raven"))
        self.assertTrue(provenance.protected_conversation("fork"))
        self.assertFalse(provenance.protected_conversation("web"))
        self.events["event"].huf_conversation = "web"
        self.assertTrue(provenance.protected_conversation("web"))

    def test_owner_cannot_read_protected_history_without_raven_authorization(self):
        self.assertIsNone(provenance.check_huf_conversation("web", "alice"))
        with self.assertRaises(frappe.PermissionError):
            provenance.check_huf_conversation("raven", "alice")
        with provenance.allow_conversation("raven", "alice"):
            self.assertIs(provenance.check_huf_conversation("raven", "alice"), True)
            for conversation, user in (("fork", "alice"), ("raven", "bob")):
                with self.assertRaises(frappe.PermissionError):
                    provenance.check_huf_conversation(conversation, user)
        with self.assertRaises(frappe.PermissionError):
            provenance.check_huf_conversation("raven", "alice")

    def test_raven_creation_preserves_frappe_permission_and_does_not_expose_history(self):
        new = frappe._dict({
            "doctype": "Agent Conversation", "name": None, "channel": bridge.PRIVATE_CHANNEL,
            "owner": "alice", "__islocal": True,
        })
        self.assertIs(provenance.record_permission(new, "create", "alice"), False)
        with provenance.allow_conversation_creation("alice"):
            self.assertIsNone(provenance.record_permission(new, "create", "alice"))
            self.assertIs(provenance.record_permission(new, "read", "alice"), False)
            self.assertIs(provenance.record_permission(new, "create", "bob"), False)
            self.assertIs(provenance.record_permission(self.conversations["raven"], "create", "alice"), False)
            new.owner = "bob"
            self.assertIs(provenance.record_permission(new, "create", "alice"), False)
        self.assertIs(provenance.record_permission(new, "create", "alice"), False)

    def test_bridge_context_cannot_authorize_another_owner_or_conversation(self):
        self.flags.dinext_ai_event = "event"
        self.assertIs(provenance.check_huf_conversation("raven", "alice"), True)
        with self.assertRaises(frappe.PermissionError):
            provenance.check_huf_conversation("fork", "alice")
        self.events["event"].requester_user = "bob"
        with self.assertRaises(frappe.PermissionError):
            provenance.check_huf_conversation("raven", "alice")

    def test_artifact_file_inherits_the_origin_of_its_message_and_run(self):
        file = frappe._dict(doctype="File", name="file", attached_to_doctype="Artifact", attached_to_name="artifact")
        artifact = self.documents["Artifact"]["artifact"]
        self.assertIs(provenance.record_permission(artifact, user="alice"), False)
        self.assertIs(provenance.file_permission(file, user="alice"), False)
        with provenance.allow_conversation("raven", "alice"):
            self.assertIsNone(provenance.file_permission(file, user="alice"))
        file.attached_to_doctype = "ToDo"
        self.assertIsNone(provenance.file_permission(file, user="alice"))

    def test_approved_tool_rechecks_each_turn_in_the_fork_lineage(self):
        self.events["fork-event"] = frappe._dict(doctype="Dinext AI Event", name="fork-event",
                                                  huf_conversation="fork", requester_user="alice",
                                                  agent="assistant", status="Delivered")
        with patch.object(bridge, "authorize_event") as access, patch.object(bridge, "_check_reads") as reads:
            self.assertIs(provenance.check_huf_conversation("fork", "alice", "approved_tool"), True)
            reads.assert_has_calls([call(self.events["fork-event"]), call(self.events["event"])])
            access.assert_has_calls([call(self.events["fork-event"]), call(self.events["event"])])
            reads.side_effect = lambda event: self.fail("Wrong worker turn") if event.name != "event" else revoked()
            del self.events["fork-event"]
            with self.assertRaises(frappe.PermissionError):
                provenance.check_huf_conversation("fork", "alice", "approved_tool")

    def test_approved_tool_rejects_missing_or_cross_owner_provenance(self):
        with patch.object(bridge, "authorize_event"), patch.object(bridge, "_check_reads"):
            self.events["event"].requester_user = "bob"
            with self.assertRaises(frappe.PermissionError):
                provenance.check_huf_conversation("fork", "alice", "approved_tool")
            self.events.clear()
            with self.assertRaises(frappe.PermissionError):
                provenance.check_huf_conversation("raven", "alice", "approved_tool")

    def test_an_existing_web_parent_stays_native_if_only_its_child_is_a_raven_fork(self):
        self.forks["fork"].parent_conversation = "web"
        self.assertFalse(provenance.protected_conversation("web"))
        self.assertTrue(provenance.protected_conversation("fork"))


def revoked():
    raise frappe.PermissionError
