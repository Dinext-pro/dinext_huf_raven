"""Synthetic DMS evidence for the existing localhost Raven corporate fixture."""
import json
import os
import time
from contextlib import contextmanager, nullcontext

import frappe
from dinext_huf_raven import bridge, cards, dms_scope, dms_settings
from dinext_huf_raven.tests import acceptance as qa, corporate_acceptance as corporate

TITLE = "Регламент Кобальтовый маяк"
CODE = "KOBALT-7319"
OLD = "KOBALT-4126"
HIDDEN = "NEFRIT-5703"
QUESTION = "Какой контрольный код указан в действующей редакции регламента «Кобальтовый маяк» в документах проекта?"
CATEGORY = "Raven DMS QA " + corporate.PROJECT


def _local():
    if frappe.local.site != "localhost" or not frappe.conf.allow_tests or frappe.session.user != "Administrator":
        raise RuntimeError("Only localhost synthetic data may be used.")


def seed():
    """The registered revisions remain in the QA project for repeatable acceptance."""
    from dinext_dms import constants as c
    from dinext_dms.ingestion import ingest, validated_operation
    from dinext_dms.revisions import register_archive

    _local()
    company = frappe.db.get_value("Project", corporate.PROJECT, "company")
    assert company and frappe.get_doc("Task", corporate.TASK).project == corporate.PROJECT
    result = {}
    for key, title, code, role in (
        ("old", TITLE, OLD, c.READER),
        ("current", TITLE, CODE, c.READER),
        ("restricted", "Регламент Нефритовый маяк", HIDDEN, c.EDITOR),
    ):
        category = CATEGORY + (" Restricted" if key == "restricted" else "")
        if not frappe.db.exists(c.CATEGORY, category):
            frappe.get_doc({"doctype": c.CATEGORY, "category_name": category, c.CATEGORY_MODE: c.ARCHIVE,
                            "roles_with_access": [{"role": role}]}).insert()
        op = "dinext-raven-rag-v2-" + corporate.PROJECT + "-" + key
        existing = frappe.db.get_value(c.REVISION, {"ingest_key": validated_operation("ingest", op)})
        if existing:
            row = frappe.get_doc(c.REVISION, existing)
            assert row.primary_name == corporate.PROJECT and row.title == title and row.category == category
        else:
            body = f"{title}. Контрольный код: {code}. Срок проверки связи составляет 17 рабочих дней."
            row = ingest(operation_id=op, title=title, document=result.get("document") if key == "current" else None,
                         filename="raven-dms-" + key + ".txt", content=body.encode(), company=company,
                         category=category, management_mode=c.ARCHIVE, primary_doctype="Project",
                         primary_name=corporate.PROJECT)
            register_archive(row.name, op + "-submit")
        # A site can have a dedicated DMS service. Refuse mismatched bench
        # environments before sending an unrelated question to the model.
        if not frappe.db.exists(c.VERSION, row.source_version_id):
            raise RuntimeError("Run acceptance with the DMS environment of the localhost web service and its worker.")
        result[key] = row.name
        if key == "old":
            result["document"] = row.document
    frappe.db.commit()
    return result


def _grant(state, index):
    user = state.users[index]
    company = frappe.db.get_value("Project", corporate.PROJECT, "company")
    for dt, name in (("Project", corporate.PROJECT), ("Company", company)):
        frappe.share.add(dt, name, user=user, read=1, notify=0)
    if index:
        qa._insert("User Permission", user=user, allow="Project", for_value=corporate.PROJECT)
        project = frappe.get_doc("Project", corporate.PROJECT)
        project.append("custom_ts_details", {
            "pt_role": "QA Engineer", "pt_participant_type": "User", "pt_participant": user,
            "allow_approval": 0, "pt_allow_pss": 0,
        }).db_insert()
        frappe.clear_document_cache("Project", corporate.PROJECT)
    frappe.clear_cache(user=user)
    frappe.db.commit()


@contextmanager
def _settings_login():
    from datetime import datetime, timedelta, timezone

    from frappe.sessions import Session, delete_session
    from werkzeug.wrappers import Request

    _local()
    previous = {key: getattr(frappe.local, key, None) for key in ("request", "request_ip", "form_dict", "session")}
    browser = None
    try:
        # Match Frappe's normal Desk session lifetime checks. The browser
        # fixture receives only this short-lived session over local stdin.
        frappe.local.request = Request.from_values(base_url="http://localhost:8000")
        frappe.local.request_ip = "127.0.0.1"
        frappe.local.form_dict = frappe._dict()
        browser = Session(
            "Administrator", full_name="Administrator", user_type="System User",
            session_end=(datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
        )
        frappe.db.commit()
    finally:
        for key, value in previous.items():
            setattr(frappe.local, key, value)
    try:
        yield {"user": "Administrator", "cookies": {
            "sid": browser.sid, "user_id": "Administrator", "full_name": "Administrator", "system_user": "yes",
        }}
    finally:
        delete_session(browser.sid, "Administrator", reason="Browser acceptance completed")
        frappe.db.commit()


@contextmanager
def fixture():
    from dinext_dms.constants import READER

    _local()
    demo = seed()
    with corporate.fixture(extra_roles=(READER, "Dinext_User")) as state:
        assert dms_scope.available(frappe.get_doc("Agent", state.agent))
        _grant(state, 0)
        _grant(state, 1)
        if os.environ.get("DINEXT_RAVEN_DMS_SETTINGS") == "1":
            template = frappe.get_doc("Agent", state.agent)
            sample = qa._insert(
                "Agent", agent_name="Raven Scope QA " + state.tag, allow_chat=0, agent_modality="Text",
                provider=template.provider, model=template.model, stt_model=template.stt_model,
                instructions="Settings-only speech agent.", allowed_users=[{"user": state.users[0]}],
            )
            state.scope_fixture = {
                "agent": sample.name, "company": frappe.db.get_value("Project", corporate.PROJECT, "company"),
                "category": CATEGORY, "chat_agent": template.name,
            }
            frappe.db.commit()
        state.corpus = demo
        state.question = QUESTION
        state.code = CODE
        with (_settings_login() if state.scope_fixture else nullcontext()) as login:
            state.settings_login = login
            yield state


def _native(state):
    from dinext_dms import chat
    with bridge.employee_context(state.users[0]):
        session = chat.open_session(filters={"category": CATEGORY, "related_records": [
            {"doctype": "Project", "name": state.project}]})["session"]
        try:
            answer = chat.ask_question(session, QUESTION)["message"]
            frappe.db.commit()
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline:
                frappe.db.rollback()
                row = chat.get_message(answer)
                if row["status"] == "Completed":
                    assert CODE in row["content"] and OLD not in row["content"], row["content"][:220]
                    assert any(ref["revision"] == state.corpus["current"] for ref in row["references"]), row["references"]
                    return
                if row["status"] in ("Cancelled", "Failed"):
                    raise AssertionError(row["status"])
                time.sleep(1)
            raise TimeoutError("DMS did not answer")
        finally:
            frappe.db.rollback()
            chat.delete_session(session)
            frappe.db.commit()


def ask(state, channel, question, index=0, expected=CODE, source=None):
    if not source:
        source = qa._send(state, state.users[index], channel, question, mention=channel == state.channel)
    info = qa._browser_request(state, {"command": "receipt", "source": source})
    assert info["replyChannel"] == channel and info["runStatus"] == "Success"
    assert info["runProvider"] == frappe.db.get_value("Agent", state.agent, "provider")
    assert not any(token in info["sharedContent"] for token in (CODE, OLD, HIDDEN))
    event = qa._event(source)
    with bridge.employee_context(state.users[index]):
        view = cards.get_message_card(info["reply"])
    checks = json.loads(event.access_checks)
    proof = [(r.get("module"), r.get("mode"), r.get("status"), len(r.get("sources", [])))
             for r in checks.get("reads", [])]
    assert view and expected in view["text"] and HIDDEN not in view["text"], (
        event.status, proof, (view or {}).get("text", "")[:240], event.huf_run)
    return event, view, proof


def run(stage="native"):
    from dinext_dms import semantic, constants as c
    from raven.api.threads import create_thread

    with fixture() as state:
        alice, bob = state.users
        corpus = state.corpus
        with bridge.employee_context(alice):
            assert dms_scope.can_use()
            assert semantic.binding(corpus["document"], corpus["current"], effective=True), "no current binding"
            assert not semantic.binding(frappe.db.get_value(c.REVISION, corpus["restricted"], "document"),
                                        corpus["restricted"], effective=True)
            selected = semantic.parse_filters({"category": CATEGORY, "related_records": [
                {"doctype": "Project", "name": state.project}]})
            matches = semantic.retrieve(QUESTION, selected, limit=6)
            revisions = {row["revision"] for row in matches}
            assert corpus["current"] in revisions, ("missing current semantic result", revisions)
            assert revisions.isdisjoint({corpus["old"], corpus["restricted"]}), "unexpected DMS revision"
            if stage == "native":
                from dinext_huf_raven.dms_search import _config

                text_hits = semantic.retrieve_text(CODE, selected, _config(), limit=6)
                assert {hit["revision"] for hit in text_hits} == {corpus["current"]}
                assert any(CODE in hit["content"] for hit in text_hits)
        if stage == "native":
            _native(state)
            return {"chat": "passed", "semantic": True, "text": True, "revision": corpus["current"]}
        root, view, proof = ask(state, state.channel, QUESTION)
        assert any(corpus["current"] in link["url"] for link in view["files"]), view["files"]
        with bridge.employee_context(bob):
            assert cards.get_message_card(root.reply_message) == view, "second reader"
        result = {"channel": proof, "reader": True, "reference": True}
        if stage == "channel":
            return result
        with bridge.employee_context(alice):
            create_thread(root.source_message)
        qa._member(root.source_message, bob)
        frappe.db.commit()
        first, _, _ = ask(state, root.source_message, QUESTION)
        follow, follow_view, _ = ask(state, root.source_message, "А сколько рабочих дней занимает проверка связи?", expected="17")
        assert first.huf_conversation == follow.huf_conversation
        assert any(corpus["current"] in link["url"] for link in follow_view["files"])
        other, _, _ = ask(state, root.source_message, QUESTION, index=1)
        assert first.huf_conversation != other.huf_conversation
        result.update(thread=True, isolated=True)
        dm, _, _ = ask(state, state.dms[0], QUESTION)
        assert dm.huf_conversation != first.huf_conversation
        old, view, _ = ask(state, state.dms[0], "Какой контрольный код указан именно в этой редакции? " +
                           dms_scope.REVISION_PATH + corpus["old"], expected=OLD)
        assert any(corpus["old"] in link["url"] for link in view["files"])
        result.update(dm=True, historical=True)
        return result


def voice(shared=False):
    """A real Raven Voice message to the assistant through the default STT model."""
    import wave
    from pathlib import Path
    from frappe.utils.file_manager import save_file
    from raven.api.raven_message import send_message_with_attachments

    with fixture() as state:
        channel = state.dms[0]
        if shared:
            from raven.api.threads import create_thread

            root, _, _ = ask(state, state.channel, QUESTION)
            channel = root.source_message
            with bridge.employee_context(state.users[0]):
                create_thread(channel)
            qa._member(channel, state.users[1])
            frappe.db.commit()
        clip = Path(frappe.get_app_path("dinext_huf_raven")).parent / "cypress/fixtures/russian-dms.wav"
        with wave.open(str(clip)) as wav:
            seconds = wav.getnframes() / wav.getframerate()
        with bridge.employee_context(state.users[0]):
            audio = save_file(f"dms-{state.tag}.wav", clip.read_bytes(), None, None, is_private=1)
            rows = send_message_with_attachments(
                channel, files=[{"file_url": audio.file_url, "voice": {"duration": seconds, "waveform": []}}],
                send_silently=True,
            )
            source = next(row.name for row in rows if row.message_type == "Voice")
            frappe.db.commit()
        event, view, proof = ask(state, channel, None, source=source)
        assert any(state.corpus["current"] in link["url"] for link in view["files"])
        if shared:
            assert _read(state.users[1], event.reply_message) == view, "voice answer not shared in thread"
        return {"voice": True, "thread_reader": bool(shared), "delivery": event.delivery_mode, "search": proof}


def _read(user, message_id):
    with bridge.employee_context(user):
        return cards.get_message_card(message_id)


def _assert_hidden(user, event):
    view = _read(user, event.reply_message)
    assert not view or not any(view.get(k) for k in ("text", "files", "actions", "records")), view


def _lifecycle(state, event):
    from dinext_dms import constants as c, semantic
    from dinext_huf_raven import chat_scope, delivery, dms_search
    from dinext_huf_raven.tests.test_card_permissions_site import _shared_surfaces

    alice, bob = state.users
    current = state.corpus["current"]
    revision = frappe.get_doc(c.REVISION, current)
    version = revision.source_version_id
    receipt = event.reply_message
    assert _read(bob, receipt)["text"]
    assert frappe.db.count(bridge.EVENT, {"source_message": event.source_message}) == 1
    delivery.deliver_event(event.name)
    assert frappe.db.get_value(bridge.EVENT, event.name, "reply_message") == receipt
    with bridge.employee_context(alice):
        _shared_surfaces(state.channel, receipt, CODE)
    frappe.db.rollback()
    # The DMS refresh must not cancel an in-flight write in the Huf transaction.
    frappe.db.set_value(bridge.EVENT, event.name, "response", "sentinel", update_modified=False)
    with bridge.employee_context(alice):
        assert dms_search.isolated(lambda: (frappe.db.rollback(), frappe.session.user)[1]) == alice
        assert frappe.db.get_value(bridge.EVENT, event.name, "response") == "sentinel"
    frappe.db.rollback()
    for dt, name, key, value in [
        (c.VERSION, version, "ocr_content", "Changed text"),
        (c.DOCUMENT, revision.document, c.EFFECTIVE, state.corpus["old"]),
        (c.DOCUMENT, revision.document, "is_deleted", 1),
        (c.DOCUMENT, revision.document, "only_me", 1),
    ]:
        try:
            frappe.db.set_value(dt, name, key, value, update_modified=False)
            _assert_hidden(bob, event)
            with bridge.employee_context(alice):
                assert not semantic.readable(json.loads(event.access_checks)["reads"][0]["sources"][0])
                scope = chat_scope.for_channel(state.channel)
                try:
                    chat_scope.conversation_for(scope, event.huf_conversation)
                except frappe.PermissionError:
                    pass
                else:
                    raise AssertionError("A stale Huf conversation was reopened")
        finally:
            frappe.db.rollback()
        assert CODE in _read(bob, receipt)["text"]
    try:
        # Restrict only this agent. Nothing in this block is committed.
        settings = frappe.get_single(dms_settings.SETTINGS)
        row = settings.append(dms_settings.SCOPES, {
            "agent": state.agent, "category_type": c.CATEGORY, "category": CATEGORY + " Restricted",
        })
        row.db_insert()
        _assert_hidden(alice, event)
        row = settings.append(dms_settings.SCOPES, {
            "agent": state.agent, "category_type": c.CATEGORY, "category": CATEGORY, "company": revision.company,
        })
        row.db_insert()
        assert CODE in _read(alice, receipt)["text"]
        tool = frappe.db.get_value("Agent Tool Function", {"tool_name": dms_scope.TOOL})
        frappe.db.delete("Agent Tool", {"parent": state.agent, "tool": tool})
        _assert_hidden(alice, event)
    finally:
        frappe.db.rollback()
    assert CODE in _read(alice, receipt)["text"]


def _idle_worker(unit, queue):
    """Refuse to stop a different bench's worker or interrupt another queue."""
    from rq import Worker
    from rq.queue import Queue
    from dinext_huf_raven.tests.corporate_voice import _service

    workers = [worker for worker in Worker.all(queue=queue)
               if worker.pid and queue.name in worker.queue_names()]
    if len(workers) != 1 or _service(unit, "is-active") != "active":
        raise RuntimeError("The test needs a single active consumer of the site's long queue.")
    worker = workers[0]
    before = _service(unit, "show", "--property=MainPID", "--value")
    if before != str(worker.pid):
        raise RuntimeError("The selected unit does not serve this site's queue.")
    for name in worker.queue_names():
        served = Queue(name, connection=queue.connection)
        if served.count or served.started_job_registry.count:
            raise RuntimeError("Wait for the site's worker to be idle.")
    return before


def recovery(worker_unit="dinext-worker-queue@long.service"):
    """Restart only the configured idle long worker around a real Raven send."""
    from frappe.utils.background_jobs import get_queue, is_job_enqueued
    from dinext_huf_raven.tests.corporate_voice import _service

    with fixture() as state:
        unit = worker_unit
        before = _idle_worker(unit, get_queue("long"))
        try:
            _service(unit, "stop")
            source = qa._send(state, state.users[0], state.channel, QUESTION, mention=True)
            pending = qa._event(source)
            assert pending.status == "Pending"
            assert is_job_enqueued(f"dinext_huf_raven.bridge.process_event-{pending.name}")
        finally:
            _service(unit, "start")
        assert _service(unit, "show", "--property=MainPID", "--value") not in {"0", before}
        event, view, proof = ask(state, state.channel, QUESTION, source=source)
        _lifecycle(state, event)
        return {"worker": True, "delivery": proof, "revocation": True, "stale_history": True,
                "transaction_isolated": True, "scope_changes": True, "idempotency": True}


def working():
    """Only the editor can see the exact linked draft, including after publication in Raven."""
    from dinext_dms import constants as c, semantic
    from dinext_dms.ingestion import ingest, validated_operation

    with fixture() as state:
        alice, bob = state.users
        op = "dinext-raven-rag-v2-" + corporate.PROJECT + "-working"
        title = "Рабочая инструкция Сапфировый маяк"
        marker = "SAFIR-3862"
        name = frappe.db.get_value(c.REVISION, {"ingest_key": validated_operation("ingest", op)})
        if not name:
            draft = ingest(operation_id=op, title=title, filename="raven-dms-working.txt",
                           content=f"{title}. Контрольный код: {marker}.".encode(),
                           company=frappe.db.get_value("Project", corporate.PROJECT, "company"),
                           category=CATEGORY, management_mode=c.ARCHIVE,
                           primary_doctype="Project", primary_name=corporate.PROJECT)
            name = draft.name
        row = frappe.get_doc(c.REVISION, name)
        assert row.primary_name == corporate.PROJECT and row.title == title and row.workflow_state == c.DRAFT
        frappe.get_doc("User", alice).add_roles(c.EDITOR)
        frappe.clear_cache(user=alice)
        frappe.db.commit()
        with bridge.employee_context(alice):
            assert not semantic.binding(row.document, name, effective=True)
            assert semantic.binding(row.document, name, effective=False)
            selection = semantic.parse_filters({"category": CATEGORY})
            assert not any(item["revision"] == name for item in semantic.retrieve(title, selection, limit=6))
        with bridge.employee_context(bob):
            assert not semantic.binding(row.document, name, effective=False)
        event, view, proof = ask(state, state.channel, "Какой контрольный код указан именно в этой редакции? " +
                                 dms_scope.REVISION_PATH + name, expected=marker)
        assert any(name in link["url"] and ("Draft" in link["name"] or "Черновик" in link["name"])
                   for link in view["files"]), view["files"]
        assert marker not in frappe.db.get_value("Raven Message", event.reply_message, "content")
        _assert_hidden(bob, event)
        return {"draft": name, "filtered": True, "editor_only": True, "search": proof}
