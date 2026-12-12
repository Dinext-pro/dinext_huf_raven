"""Verify the final record and list vetoes with the primary site's SQL engine."""

from unittest import TestCase
from unittest.mock import patch

import frappe

from dinext_huf_raven import provenance


def _put(doctype, name, **fields):
    row = frappe.get_doc({"doctype": doctype, "name": name, **fields})
    row.db_insert()
    return row


def _registered_test_hooks(original_hooks):
    record_hook = "dinext_huf_raven.provenance.record_permission"
    file_hook = "dinext_huf_raven.provenance.file_permission"
    query_hook = "dinext_huf_raven.provenance.query_condition"

    def hooks(name, *args, **kwargs):
        result = original_hooks(name, *args, **kwargs)
        if name not in {"final_has_permission", "final_permission_query_conditions"}:
            return result
        result = dict(result or {})
        for doctype in (*provenance._FILE_PARENTS, "File"):
            method = query_hook if name == "final_permission_query_conditions" else (
                file_hook if doctype == "File" else record_hook
            )
            registered = list(result.get(doctype, []))
            if method not in registered:
                registered.append(method)
            result[doctype] = registered
        return result

    return hooks


def _check_docs(assertions, private, public, user):
    for protected, native in zip(private, public, strict=True):
        doctype = protected.doctype
        names = [protected.name, native.name]
        visible = frappe.get_list(doctype, filters={"name": ["in", names]}, pluck="name")
        assertions.assertEqual(visible, [native.name], doctype)
        assertions.assertFalse(frappe.has_permission(doctype, doc=protected, ptype="read", user=user), doctype)
        with provenance.allow_conversation(private[0].name, user):
            visible = frappe.get_list(doctype, filters={"name": ["in", names]}, pluck="name")
            assertions.assertEqual(set(visible), set(names), doctype)
            assertions.assertTrue(frappe.has_permission(doctype, doc=protected, ptype="read", user=user), doctype)


def _record_chain(tag, channel):
    def name(label):
        return f"provenance-{tag}-{label}"

    conversation = _put("Agent Conversation", name("conversation"), channel=channel, status="Active")
    run = _put("Agent Run", name("run"), conversation=conversation.name)
    message = _put("Agent Message", name("message"), agent_run=run.name)
    tool_call = _put("Agent Tool Call", name("call"), agent_run=run.name)
    context = _put("Agent Context Artifact", name("context"), agent_run=run.name)
    artifact = _put("Artifact", name("artifact"), message=message.name)
    attachment = _put("File", name("file"), file_name=name("mock.txt"), is_private=1,
                      file_url="/private/files/" + name("mock.txt"),
                      attached_to_doctype="Artifact", attached_to_name=artifact.name)
    return conversation, run, message, tool_call, context, artifact, attachment


def run():
    if frappe.local.site != "localhost" or frappe.session.user != "Administrator":
        raise RuntimeError("Provenance tests need the primary localhost site.")
    check = TestCase()
    actor = frappe.session.user
    tag = frappe.generate_hash(length=12)
    try:
        private = _record_chain(tag + "-raven", "raven")
        ordinary = _record_chain(tag + "-web", "web")
        fork = _put("Agent Conversation", f"provenance-{tag}-fork", channel="web", status="Active")
        linked = _put("Agent Conversation", f"provenance-{tag}-event", channel="web", status="Active")
        _put(provenance.FORK, fork.name, conversation=fork.name, parent_conversation=ordinary[0].name)
        _put(provenance.EVENT, f"provenance-{tag}-marker", huf_conversation=linked.name,
             requester_user=actor, source_message=f"provenance-{tag}-source")
        with patch.object(frappe, "get_hooks", side_effect=_registered_test_hooks(frappe.get_hooks)):
            _check_docs(check, private, ordinary, actor)
            visible = frappe.get_list(
                provenance.CONVERSATION, filters={"name": ["in", [ordinary[0].name, fork.name, linked.name]]},
                pluck="name",
            )
            check.assertEqual(visible, [ordinary[0].name])
            check.assertFalse(frappe.has_permission(provenance.CONVERSATION, doc=fork, ptype="read"))
            check.assertFalse(frappe.has_permission(provenance.CONVERSATION, doc=linked, ptype="read"))
        return {"ordinary_history": True, "final_record_and_file_vetoes": True,
                "final_list_vetoes": True, "fork_and_event_markers": True}
    finally:
        frappe.db.rollback()
