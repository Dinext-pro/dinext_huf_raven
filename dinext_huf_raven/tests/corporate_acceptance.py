"""Permission-scoped live acceptance in the existing localhost QA project."""

import json
import os
import re
import secrets
import time
from contextlib import contextmanager
from tempfile import NamedTemporaryFile

import frappe

from dinext_huf_raven import bridge, dms_settings
from dinext_huf_raven.tests import acceptance


PROJECT = "QA-AI-FA85F4EA"
TASK = "TASK-2026-00453"
WORKSPACE = "Dinext AI QA FA85F4EA"
CHANNEL = "dinext-ai-qa-fa85f4ea-assistant-check"


@contextmanager
def fixture(model=None, *, extra_roles=()):
    with acceptance._fixture_lock() as path:
        acceptance._restore_snapshot(path)
        snapshot = path.with_name("dinext-raven-corporate-acceptance.json")
        if snapshot.exists():
            _recover(snapshot)
        settings = frappe.get_single(acceptance.SETTINGS)
        members = frappe.get_all("Raven Channel Member", filters={"channel_id": CHANNEL}, pluck="user_id")
        mapping = frappe.db.get_value(
            "Dinext AI Bot", {"raven_user": ["in", members], "agent": ["is", "set"]},
            ["agent", "raven_bot"], as_dict=True, order_by="legacy desc, creation asc",
        )
        if not mapping:
            raise RuntimeError("The localhost QA channel needs a mapped Huf bot.")
        agent = frappe.get_doc("Agent", mapping.agent)
        bot = frappe.get_doc("Raven Bot", mapping.raven_bot)
        task = frappe.get_doc("Task", TASK)
        if (
            not settings.enabled or agent.provider.lower() == acceptance.PROVIDER
            or (model and agent.model != model)
            or task.project != PROJECT
            or frappe.db.get_value("Raven Channel", CHANNEL, ["workspace", "type"]) != (WORKSPACE, "Private")
            or not frappe.db.exists("Raven Channel Member", {"channel_id": CHANNEL, "user_id": bot.raven_user})
        ):
            raise RuntimeError("The configured corporate assistant and localhost QA project are required.")
        tag = secrets.token_hex(10)
        state = frappe._dict(
            users=[f"ai-qa-{tag}-{i}@example.invalid" for i in (1, 2)],
            tag=tag, workspace=WORKSPACE, channel=CHANNEL, task=TASK, project=task.project, subject=task.subject,
            proposed_subject=f"Browser acceptance {tag}", bot=bot.name, agent=agent.name,
            password=secrets.token_urlsafe(30), corporate=True,
        )
        _snapshot(snapshot, state)
        try:
            # Set every user's roles before the first commit can queue Contact creation.
            acceptance._create_users(state, {0: ("Dinext_User", *extra_roles), 1: extra_roles})
            for user in state.users:
                acceptance._insert("Raven Workspace Member", workspace=WORKSPACE, user=user)
                acceptance._member(CHANNEL, user)
                _grant_agent(agent, user)
            frappe.share.add("Task", TASK, user=state.users[0], read=1, write=1, notify=0)
            alice = state.users[0]
            acceptance._insert("User Permission", user=alice, allow="Project", for_value=PROJECT)
            frappe.clear_cache(user=alice)
            project = frappe.get_doc("Project", PROJECT)
            member = project.append("custom_ts_details", {
                "pt_role": "QA Engineer", "pt_participant_type": "User", "pt_participant": alice,
                "allow_approval": 0, "pt_allow_pss": 0,
            })
            member.db_insert()
            frappe.clear_document_cache("Project", PROJECT)
            with bridge.employee_context(alice):
                # Frappe may reuse the last deleted sequence number. A unique fixture name
                # cannot inherit Raven links left by a previous record with that number.
                disposable = frappe.get_doc({
                    "doctype": "Task", "project": PROJECT, "subject": f"Delete acceptance {tag}",
                }).insert(set_name=f"DINEXT-RAVEN-QA-{tag}")
            state.delete_task = disposable.name
            frappe.share.add("Task", disposable.name, user=alice, read=1, write=1, notify=0)
            _snapshot(snapshot, state)
            acceptance._create_dms(state)
            with bridge.employee_context(alice):
                assert frappe.has_permission("Task", "write", TASK)
                assert frappe.has_permission("Task", "read", disposable)
                assert frappe.has_permission("Task", "write", disposable)
                state.may_delete_disposable = frappe.has_permission("Task", "delete", disposable)
            with bridge.employee_context(state.users[1]):
                assert not frappe.has_permission("Task", "read", TASK)
            frappe.db.commit()
            yield state
        finally:
            _recover(snapshot)


def _snapshot(path, state):
    fields = ("tag", "agent", "subject", "delete_task")
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as scratch:
        json.dump({key: state.get(key) for key in fields}, scratch)
        scratch.flush()
        os.fsync(scratch.fileno())
    os.replace(scratch.name, path)


def _recover(path):
    snapshot = frappe._dict(json.loads(path.read_text()))
    if not re.fullmatch(r"[0-9a-f]{20}", snapshot.tag):
        raise RuntimeError("Invalid local corporate acceptance snapshot.")
    state = frappe._dict(
        **snapshot, users=[f"ai-qa-{snapshot.tag}-{i}@example.invalid" for i in (1, 2)],
        workspace=WORKSPACE, channel=CHANNEL, task=TASK,
        proposed_subject=f"Browser acceptance {snapshot.tag}",
    )
    frappe.db.rollback()
    try:
        _restore_task(state)
    finally:
        frappe.db.rollback()
        _retry_cleanup(state)
    path.unlink()


def _retry_cleanup(state):
    deadline = None
    delay = 0.5
    while True:
        try:
            _cleanup(state)
            return
        except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
            frappe.db.rollback()
            now = time.monotonic()
            if deadline is None:
                # A single InnoDB lock wait can outlast the retry window.
                deadline = now + 45
            if now + delay >= deadline:
                raise
            time.sleep(delay)
            if time.monotonic() >= deadline:
                raise
            delay = min(delay * 2, 5)


def _grant_agent(agent, user):
    from huf.ai.agent.access import check_agent_access

    if check_agent_access(agent, user):
        return
    # Scoped child rows preserve the live model, tool list, other users and
    # agent roles. Avoid saving an entire shared Agent document.
    grant = agent.append("allowed_users", {"user": user})
    grant.db_insert()
    frappe.clear_document_cache("Agent", agent.name)
    assert check_agent_access(frappe.get_doc("Agent", agent.name), user)


def _restore_task(state):
    if frappe.db.get_value("Task", state.task, "subject") != state.proposed_subject:
        return
    task = frappe.get_doc("Task", state.task, for_update=True)
    if task.subject == state.proposed_subject:
        task.subject = state.subject
        task.save()
    frappe.db.commit()


def _cleanup(state):
    for user in state.users:
        if frappe.db.exists("User", user):
            frappe.db.set_value("User", user, "enabled", 0)
        acceptance._clear_user_sessions(user)
    frappe.db.commit()
    shares = [name for name in (state.task, state.get("delete_task")) if name]
    grant = frappe.get_meta("Agent").get_field("allowed_users").options
    sample = "Raven Scope QA " + state.tag
    if frappe.db.exists("Agent", {"name": sample, "allow_chat": 0}):
        frappe.db.delete(dms_settings.ROW, {
            "parent": dms_settings.SETTINGS, "parenttype": dms_settings.SETTINGS,
            "parentfield": dms_settings.SCOPES, "agent": sample,
        })
        frappe.clear_document_cache(dms_settings.SETTINGS, dms_settings.SETTINGS)
        acceptance._delete("Agent", sample)
    for user in state.users:
        acceptance._delete_where("User Permission", user=user, allow="Project", for_value=PROJECT)
        frappe.db.delete("Project Team Details", {
            "parent": PROJECT, "parenttype": "Project",
            "parentfield": "custom_ts_details", "pt_participant": user,
        })
        acceptance._delete_where("Raven Workspace Member", workspace=state.workspace, user=user)
        acceptance._delete_where("Raven Channel Member", channel_id=state.channel, user_id=user)
        acceptance._delete_where("DocShare", share_doctype="Task", share_name=["in", shares], user=user)
        # The DMS fixture also shares these records. Include them in the existing retry
        # and crash recovery path, scoped to the disposable accounts in this snapshot.
        acceptance._delete_where("DocShare", share_doctype="Project", share_name=PROJECT, user=user)
        acceptance._delete_where("DocShare", share_doctype="Company",
                                 share_name=frappe.db.get_value("Project", PROJECT, "company"), user=user)
        acceptance._delete_where("DocShare", share_doctype=acceptance.SETTINGS, share_name=acceptance.SETTINGS, user=user)
        frappe.db.delete(grant, {
            "parent": state.agent, "parenttype": "Agent", "parentfield": "allowed_users", "user": user,
        })
    frappe.clear_document_cache("Agent", state.agent)
    frappe.clear_document_cache("Project", PROJECT)
    frappe.db.commit()
    if state.get("delete_task") and frappe.db.exists("Task", {
        "name": state.delete_task, "project": PROJECT, "owner": state.users[0],
        "subject": ["in", [f"Delete acceptance {state.tag}", f"Concurrent decision QA {state.tag}"]],
    }):
        acceptance._delete("Task", state.delete_task)
    owner_filter = ["in", state.users]
    authored = frappe.get_all("Raven Message", filters={"channel_id": state.channel, "owner": owner_filter}, pluck="name")
    receipts = frappe.get_all(acceptance.EVENT, filters={"agent": state.agent, "requester_user": owner_filter},
                              pluck="reply_message")
    thread_roots = [name for name in authored + receipts if name]
    if thread_roots:
        acceptance._delete_where("Raven Channel", workspace=state.workspace, is_thread=1, name=["in", thread_roots])
    acceptance._delete_event_data(state, {"requester_user": owner_filter})
    acceptance._delete_where("Raven Message", channel_id=state.channel, owner=owner_filter)
    frappe.db.commit()
    for user in state.users:
        acceptance._delete_users(frappe._dict(users=[user]))
        frappe.db.commit()


def query_proof(state, event):
    for call in frappe.get_all("Agent Tool Call", filters={
        "agent_run": event.huf_run, "tool": "dinext_query", "status": "Completed",
    }, fields=["tool_args", "tool_result"]):
        arguments = frappe.parse_json(call.tool_args)
        result = frappe.parse_json(call.tool_result)
        parameters = arguments.get("parameters") or {}
        if (arguments.get("operation") == "get_document"
                and parameters.get("doctype") == result.get("doctype") == "Task"
                and parameters.get("name") == state.task):
            document = result.get("document", {})
            return {"project": document.get("project"), "subject": document.get("subject")}
    return None


def proposal_attempts(event):
    attempts = []
    for raw in frappe.get_all("Agent Tool Call", filters={"agent_run": event.huf_run, "tool": "dinext_propose"},
                              pluck="tool_args"):
        arguments = frappe.parse_json(raw)
        if isinstance(arguments, dict):
            attempts.append({key: arguments.get(key) for key in ("operation", "doctype", "name")})
    return attempts

def check_linked_delete():
    """Verify that the ERP deletion used by an assistant rejects a linked Task on localhost."""
    from dinext_huf_raven import actions

    with fixture() as state:
        link = frappe.get_doc({
            "doctype": "Raven Channel", "channel_name": "erp-link-check-" + state.tag,
            "workspace": state.workspace, "type": "Private",
            "linked_doctype": "Task", "linked_document": state.delete_task,
        })
        link.flags.do_not_add_member = True
        link.insert(ignore_permissions=True)
        try:
            assert state.may_delete_disposable
            payload = {"operation": "delete", "doctype": "Task", "name": state.delete_task, "values": {}}
            with bridge.employee_context(state.users[0]):
                doc, _ = actions._prepare(payload, lock=True)
                try:
                    actions._execute(payload, doc)
                except frappe.LinkExistsError:
                    assert frappe.db.exists("Task", state.delete_task)
                    assert frappe.db.exists("Raven Channel", link.name)
                else:
                    raise AssertionError("A linked Task was deleted")
        finally:
            # The channel is created solely inside this uncommitted validation.
            frappe.db.rollback()
        return {"linked_delete_rejected": True}
