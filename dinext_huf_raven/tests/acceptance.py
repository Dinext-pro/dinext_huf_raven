"""Local Raven/Huf acceptance with disposable employees, channels and configuration."""

import fcntl
import json
import os
import re
import secrets
import signal
import sys
import time
from contextlib import contextmanager
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile
from unittest.mock import patch

import frappe
from frappe.utils.password import update_password

from dinext_huf_raven import bridge, delivery
from dinext_huf_raven.raven_context import EVENT


MARKER = "__TEST_SCENARIO__:TEST_TEXT"
TEST_REPLY = "This is a deterministic TEST_TEXT response from the HUF test provider."
PROVIDER = "test_provider"
SETTINGS = "Dinext AI Settings"


def _insert(doctype, **fields):
    return frappe.get_doc({"doctype": doctype, **fields}).insert(ignore_permissions=True)


def _delete(doctype, name):
    if name and frappe.db.exists(doctype, name):
        frappe.delete_doc(doctype, name, ignore_permissions=True, force=True, delete_permanently=True)


def _delete_where(doctype, **filters):
    for name in frappe.get_all(doctype, filters=filters, pluck="name"):
        _delete(doctype, name)


def _member(channel, user):
    if not frappe.db.exists("Raven Channel Member", {"channel_id": channel, "user_id": user}):
        doc = frappe.get_doc({"doctype": "Raven Channel Member", "channel_id": channel, "user_id": user})
        doc.flags.ignore_system_message = True
        doc.insert(ignore_permissions=True)


def _create_users(state, extra_roles=None):
    extra_roles = extra_roles or {}
    language = "ru" if os.environ.get("DINEXT_RAVEN_ACCEPTANCE_LANGUAGE") == "ru" else "en"
    for index, address in enumerate(state.users):
        roles = dict.fromkeys(("Raven User", "Huf User", *extra_roles.get(index, ())))
        _insert("User", email=address, first_name=f"QA {index + 1} Raven{state.tag[:8]}", language=language, enabled=1,
                send_welcome_email=0, roles=[{"role": role} for role in roles])
        update_password(address, state.password)
        frappe.db.set_value("Raven User", address, "onboarded", 1)


def _create(state, model):
    from dinext_huf_raven.bots import MAPPING, reconcile
    from dinext_huf_raven.setup import provision

    _create_users(state)
    if not model:
        if state.owns_provider:
            _insert("AI Provider", provider_name=PROVIDER, provider_brand="other", api_key="local-test-placeholder")
        _insert("AI Model", model_name=state.test_model, provider=PROVIDER, modalities="Text")
        model = state.test_model
    settings = frappe.get_single(SETTINGS)
    if not settings.enabled:
        settings.enabled = 1
        settings.save()
    provision(agent=state.agent, model=model, users=state.users)
    reconcile(state.agent)
    if frappe.db.get_value(MAPPING, {"agent": state.agent}, "raven_bot") != state.bot:
        raise RuntimeError("The fixture's agent did not get its own Raven bot.")
    # Exercise the ERP tool and card path used by existing installations, too.
    frappe.db.set_value(MAPPING, {"agent": state.agent}, "legacy", 1)
    with bridge.employee_context(state.users[0]):
        workspace = _insert("Raven Workspace", workspace_name=state.workspace, type="Private")
        for user in [state.users[1], state.bot]:
            _insert("Raven Workspace Member", workspace=workspace.name, user=user)
        channel = _insert("Raven Channel", channel_name="acceptance", workspace=workspace.name, type="Private")
        state.channel = channel.name
        for user in [state.users[1], state.bot]:
            _member(channel.name, user)
    _create_dms(state)
    frappe.db.commit()


def _create_dms(state):
    bot = frappe.get_doc("Raven Bot", state.bot)
    state.dms = []
    for user in state.users:
        with bridge.employee_context(user):
            state.dms.append(bot.create_direct_message_channel(user))


def _cleanup(state):
    # Restore the singleton before deleting anything it may still reference.
    current = frappe.get_single(SETTINGS)
    if current.enabled and not state.settings["enabled"]:
        current.enabled = 0
        current.save()
    frappe.db.commit()
    _delete_event_data(state, {"raven_bot": state.bot})
    # Raven's channel controller removes its messages. Delete threads while their
    # root messages still exist and before the workspace removes the parent.
    if frappe.db.exists("Raven Workspace", state.workspace):
        _delete_where("Raven Channel", workspace=state.workspace, is_thread=1)
        _delete("Raven Workspace", state.workspace)
    _delete_users(state)
    if frappe.db.table_exists("Dinext AI Bot"):
        _delete_where("Dinext AI Bot", raven_bot=state.bot)
    _delete("Agent", state.agent)
    _delete("Raven Bot", state.bot)
    # Raven clears the bot link before deleting its user. Some v3 versions
    # leave that synthetic profile in the directory after the bot is gone.
    if frappe.db.exists("Raven User", {"name": state.bot, "type": "Bot", "bot": ["is", "not set"]}):
        _delete("Raven User", state.bot)
    _delete("AI Model", state.test_model)
    if state.owns_provider and not frappe.db.exists("AI Model", {"provider": PROVIDER}):
        _delete("AI Provider", PROVIDER)
    frappe.db.commit()


def _delete_event_data(state, scope):
    from functools import partial

    if frappe.db.exists("DocType", "Dinext AI Action"):
        _delete_where("Dinext AI Action", requester_user=["in", state.users])
    for event in frappe.get_all(EVENT, filters={"agent": state.agent, **scope},
                                fields=["name", "requester_user", "reply_message", "status_message"]):
        # The owning application, not generic File deletion, removes protected artifacts.
        attached = {"attached_to_doctype": EVENT, "attached_to_name": event.name, "owner": event.requester_user}
        for file in frappe.db.get_values("File", attached, ["name", "file_url"], as_dict=True):
            from frappe.core.doctype.file.managed import is_managed_file_url, managed_file_path

            if is_managed_file_url(file.file_url):
                path = managed_file_path(file.file_url)
                frappe.db.delete("File", {**attached, "name": file.name, "file_url": file.file_url})
                frappe.db.after_commit.add(partial(path.unlink, missing_ok=True))
        _delete(EVENT, event.name)
        _delete("Raven Message", event.reply_message)
        _delete("Raven Message", event.status_message)
    for conversation in frappe.get_all("Agent Conversation",
                                       filters={"agent": state.agent, "owner": ["in", state.users]}, pluck="name"):
        for doctype in ("Agent Tool Call", "Agent Message", "Agent Run"):
            _delete_where(doctype, conversation=conversation)
        _delete("Agent Conversation", conversation)


def _clear_user_sessions(user):
    from frappe.sessions import clear_sessions

    if not re.fullmatch(r"ai-qa-[0-9a-f]{20}-[12]@example\.invalid", user):
        raise RuntimeError("Only generated Raven acceptance sessions can be cleared.")
    clear_sessions(user=user, keep_current=False, force=True)


def _delete_users(state):
    for user in state.users:
        _clear_user_sessions(user)
        _delete_where("File", owner=user)
        for field in ("dm_user_1", "dm_user_2"):
            _delete_where("Raven Channel", **{field: user, "is_direct_message": 1})
        _delete_where("Huf User Role", user=user)
        _delete("User", user)


@contextmanager
def _fixture_lock():
    from raven.notification import push_disabled

    if frappe.local.site != "localhost" or frappe.session.user != "Administrator" or not push_disabled():
        raise RuntimeError("This fixture requires the localhost bench console and disabled Raven push notifications.")
    folder = Path(frappe.get_site_path("private"))
    with (folder / "dinext-raven-acceptance.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("Another localhost assistant fixture is active.") from error
        old_flags = frappe.flags.in_test, frappe.flags.mute_emails
        frappe.flags.in_test = frappe.flags.mute_emails = True
        try:
            yield folder / "dinext-raven-acceptance.json"
        finally:
            frappe.flags.in_test, frappe.flags.mute_emails = old_flags


def _state(tag, settings, owns_provider):
    if not re.fullmatch(r"[0-9a-f]{20}", tag) or set(settings) != {"enabled"}:
        raise RuntimeError("Invalid local assistant fixture snapshot.")
    return frappe._dict(
        users=[f"ai-qa-{tag}-{i}@example.invalid" for i in (1, 2)],
        tag=tag, workspace=f"AI QA {tag}", bot=f"AI QA Agent {tag}", agent=f"AI QA Agent {tag}",
        test_model=f"dinext-qa-{tag}", owns_provider=owns_provider, settings=settings,
    )


def _restore_snapshot(path):
    if not path.exists():
        return False
    state = _state(**json.loads(path.read_text()))
    frappe.db.rollback()
    _cleanup(state)
    path.unlink()
    return True


def cleanup_interrupted():
    """Restore a killed fixture's recorded settings and exact synthetic identities."""
    with _fixture_lock() as path:
        return _restore_snapshot(path)


@contextmanager
def fixture(model=None):
    with _fixture_lock() as path:
        _restore_snapshot(path)
        original = frappe.get_single(SETTINGS)
        settings = {"enabled": original.enabled}
        state = _state(secrets.token_hex(10), settings, not model and not frappe.db.exists("AI Provider", PROVIDER))
        state.password = secrets.token_urlsafe(30)
        with _active_fixture(state, model, path):
            yield state


@contextmanager
def _active_fixture(state, model, path):
    for doctype, name in [("User", user) for user in state.users] + [
        ("Agent", state.agent), ("Raven Bot", state.bot), ("Raven User", state.bot),
        ("Raven Workspace", state.workspace), ("AI Model", state.test_model),
    ]:
        if frappe.db.exists(doctype, name):
            raise RuntimeError("A generated fixture identity already exists.")
    # Record the previous enabled state and the unique QA tag. It
    # survives an abrupt browser/worker kill without retaining any credentials.
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as scratch:
        json.dump({key: state[key] for key in ("tag", "settings", "owns_provider")}, scratch)
        scratch.flush()
        os.fsync(scratch.fileno())
    os.replace(scratch.name, path)
    try:
        _create(state, model)
        yield
    finally:
        frappe.db.rollback()
        _cleanup(state)
        path.unlink()


def _send(state, user, channel, text, mention=False, files=None):
    from raven.api.raven_message import send_message_with_attachments

    prefix = f'<span data-type="userMention" data-id="{escape(state.bot)}">@QA</span> ' if mention else ""
    with bridge.employee_context(user):
        created = send_message_with_attachments(
            channel, content=f"<p>{prefix}{escape(text)}</p>", files=files or [],
            client_id=secrets.token_hex(16), send_silently=True,
        )
        frappe.db.commit()
    return created[-1].name


def _event(source):
    return frappe.get_doc(EVENT, {"source_message": source})


def _complete(source):
    event = _event(source)
    bridge.process_event(event.name)
    delivery.deliver_event(event.name)
    frappe.db.commit()
    event.reload()
    assert event.status == "Delivered", (source, event.status, event.huf_run)
    return event


def _assert_reply(event, channel):
    reply = frappe.get_doc("Raven Message", event.reply_message)
    assert reply.channel_id == channel and reply.is_bot_message and TEST_REPLY in reply.content
    run = frappe.get_doc("Agent Run", event.huf_run)
    assert run.provider == PROVIDER and run.status == "Success" and run.owner == event.requester_user


def exercise(state):
    """Exercise actual Raven hooks, Huf TEST_TEXT, durable recovery and deterministic revocation."""
    from frappe.utils.file_manager import save_file

    alice, bob = state.users
    with patch.object(bridge, "_queue"):
        dm_source = _send(state, alice, state.dms[0], MARKER + " DM")
        dm = _complete(dm_source)
        _assert_reply(dm, state.dms[0])
        first_receipt = dm.reply_message
        with bridge.employee_context(alice):
            assert bridge.on_message(frappe.get_doc("Raven Message", dm_source)) == dm.name
        query = {"channel_id": state.dms[0], "is_bot_message": 1, "content": ["like", f"%{TEST_REPLY}%"]}
        assert frappe.db.count("Raven Message", query) == 1
        replay = _complete(dm_source)
        assert replay.reply_message == first_receipt and replay.huf_run == dm.huf_run
        assert frappe.db.count("Raven Message", query) == 1

        source = _send(state, alice, state.channel, MARKER + " shared", mention=True)
        group = _complete(source)
        _assert_reply(group, state.channel)
        assert not group.status_message
        assert dm.huf_conversation != group.huf_conversation

        from raven.api.threads import create_thread

        with bridge.employee_context(alice):
            create_thread(source)
        _member(source, bob)
        frappe.db.commit()

        first = _complete(_send(state, alice, source, MARKER + " follow-up"))
        _assert_reply(first, source)
        assert first.huf_conversation != group.huf_conversation
        continuation = _complete(_send(state, alice, source, MARKER + " another follow-up"))
        assert continuation.huf_conversation == first.huf_conversation
        bob_event = _complete(_send(state, bob, source, MARKER + " another employee"))
        _assert_reply(bob_event, source)
        assert bob_event.huf_conversation != first.huf_conversation

        with bridge.employee_context(alice):
            file = save_file("qa-" + state.tag + ".txt", b"Synthetic report only", None, None, is_private=1)
        file_source = _send(state, alice, state.dms[0], MARKER + " attachment",
                            files=[{"file_url": file.file_url, "file_size": file.file_size}])
        file_event = _complete(file_source)
        assert len(json.loads(file_event.source_parts)) == 1
        run_files = frappe.parse_json(frappe.db.get_value("Agent Run", file_event.huf_run, "runtime_context"))["files"]
        assert [item["file_id"] for item in run_files] == [file.name]

        revoked = _event(_send(state, bob, state.channel, MARKER + " revoke", mention=True))
        bridge.process_event(revoked.name)
        revoked.reload()
        assert revoked.status == "Ready"
        member = frappe.db.get_value("Raven Channel Member", {"user_id": bob, "channel_id": state.channel})
        _delete("Raven Channel Member", member)
        frappe.db.commit()
        delivery.deliver_event(revoked.name)
        revoked.reload()
        assert revoked.status == "Denied" and not revoked.reply_message and not revoked.response
    return {"provider": PROVIDER, "direct_message": True, "mention": True, "thread": True,
            "per_employee_conversations": True, "duplicate": True, "attachment": True, "revoked": True}


def run():
    """bench --site localhost execute dinext_huf_raven.tests.acceptance.run"""
    from dinext_huf_raven.tests.test_business_site import exercise as exercise_business

    with fixture() as state:
        return {"raven": exercise(state), "business": exercise_business(state)}


def run_corporate(model=None):
    """Verify the configured corporate model through real localhost workers."""
    from dinext_huf_raven.tests.corporate_acceptance import fixture as corporate_fixture

    with corporate_fixture(model) as state:
        source = _send(state, state.users[0], state.channel, "Reply with DINEXT_OK.", mention=True)
        receipt = _browser_request(state, {"command": "receipt", "source": source})
        assert receipt["replyChannel"] == state.channel
        run = frappe.get_doc("Agent Run", receipt["run"])
        assert run.status == "Success" and run.provider.lower() != PROVIDER
        assert "DINEXT_OK" in (frappe.get_doc("Raven Message", receipt["reply"]).content or "")
        return {"provider": run.provider, "worker_delivered_channel_reply": True}


def run_corporate_conversations(model=None):
    """Exercise Raven delivery and isolation through the configured corporate provider and normal workers."""
    from raven.api.threads import create_thread

    from dinext_huf_raven.tests.corporate_acceptance import fixture as corporate_fixture

    with corporate_fixture(model) as state:
        alice, bob = state.users
        provider = frappe.get_doc("Agent", state.agent).provider
        marker = "DINEXT_THREAD_QA_OK"

        def ask(user, destination, *, mention=False):
            source = _send(state, user, destination, f"Ответь только {marker}.", mention=mention)
            receipt = _browser_request(state, {"command": "receipt", "source": source})
            assert receipt["replyChannel"] == destination
            assert receipt["runStatus"] == "Success" and receipt["runProvider"] == provider
            assert marker in receipt["sharedContent"]
            return source, receipt

        root, _ = ask(alice, state.channel, mention=True)
        with bridge.employee_context(alice):
            create_thread(root)
        _member(root, bob)
        frappe.db.commit()

        _, first = ask(alice, root)
        _, continuation = ask(alice, root)
        assert continuation["conversation"] == first["conversation"]
        _, different_employee = ask(bob, root)
        assert different_employee["conversation"] != first["conversation"]

        _, dm = ask(alice, state.dms[0])
        assert dm["conversation"] != continuation["conversation"]
        return {
            "provider": provider,
            "channel_mention": True,
            "thread_continuation": True,
            "thread_employee_isolation": True,
            "direct_message": True,
        }


def run_corporate_panel(model=None):
    """Exercise personal Huf chat controls with rollback on the localhost QA site."""
    from dinext_huf_raven import chat
    from dinext_huf_raven.tests.corporate_acceptance import fixture as corporate_fixture

    with corporate_fixture(model) as state:
        employee, peer = state.users
        dm = state.dms[0]
        marker = "DINEXT_PANEL_QA_OK"
        source = _send(state, employee, dm, f"Reply with {marker}.")
        receipt = _browser_request(state, {"command": "receipt", "source": source})
        name = receipt["conversation"]
        assert receipt["runStatus"] == "Success" and receipt["replyChannel"] == dm

        def pinned():
            return any(row.name == name and row.pinned for row in chat.window(dm)["conversations"])

        try:
            with bridge.employee_context(employee):
                initial = chat.window(dm)
                assert initial["active"] == name
                reply = next(row for row in initial["history"] if row["role"] == "assistant")
                feedback = chat.action(dm, "feedback", conversation=name, payload={
                    "message": reply["name"], "feedback": "Thumbs Up",
                })
                assert frappe.db.get_value("Agent Run Feedback", feedback["name"], "feedback") == "Thumbs Up"
                rated = chat.window(dm, conversation=name)["history"]
                assert any(row["name"] == reply["name"] and row.get("feedback") == "Thumbs Up" for row in rated)
                title = "Huf panel " + state.tag
                chat.action(dm, "rename", conversation=name, payload={"title": title})
                assert frappe.db.get_value("Agent Conversation", name, "title") == title
                native_pin = chat.action(dm, "pin", conversation=name)
                assert native_pin["conversation"] == name and pinned()
                chat.action(dm, "unpin", conversation=name)
                assert not pinned()

                allowed_projects = initial["can_create_project"]
                if allowed_projects:
                    project = chat.action(dm, "create_project", payload={"title": title})
                    moved = chat.action(dm, "move", conversation=name, payload={"project": project["name"]})
                    assert moved["project"] == project["name"]

                fork = chat.action(dm, "fork", conversation=name, payload={"mode": "full_history"})["conversation"]
                assert fork != name
                history = chat.window(dm, conversation=fork)["history"]
                assert any(row["role"] == "assistant" and marker in row["content"] for row in history)
                new = chat.action(dm, "new")["conversation"]
                assert new not in {fork, name} and chat.window(dm)["active"] == new

            with bridge.employee_context(peer):
                try:
                    chat.action(state.dms[1], "open", conversation=fork)
                except frappe.PermissionError:
                    pass
                else:
                    raise AssertionError("Another employee opened the personal Huf fork.")

            return {
                "rename_pin_and_unpin": True,
                "feedback": True,
                "project_create_and_move": allowed_projects,
                "fork_and_history": True,
                "new_chat_and_employee_isolation": True,
            }
        finally:
            frappe.db.rollback()


def _browser_request(state, request):
    """Cypress talks over local stdin. No fixture management endpoint is exposed on the site."""
    if request["command"] == "fixture":
        raven_user = frappe.db.get_value("Raven Bot", state.bot, "raven_user")
        keys = ("workspace", "channel", "dms", "tag")
        if state.corporate:
            keys += ("task", "project", "subject", "proposed_subject", "delete_task")
        return {
            **{key: state[key] for key in keys},
            "corporate": bool(state.corporate),
            **({"corpus": state.corpus, "question": state.question, "code": state.code}
               if state.get("corpus") else {}),
            "mayDeleteDisposable": state.get("may_delete_disposable"),
            "language": frappe.db.get_value("User", state.users[0], "language"),
            **({"scopeFixture": state.scope_fixture} if state.scope_fixture else {}),
            "bot": raven_user,
            "botLabel": frappe.db.get_value("Raven User", raven_user, "full_name"),
            "peer": state.users[1],
            "peerLabel": frappe.db.get_value("Raven User", state.users[1], "full_name"),
        }
    if request["command"] == "actionStatus" and state.corporate:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            frappe.db.rollback()
            status = frappe.db.get_value("Dinext AI Action", {
                "name": request["action"], "requester_user": ["in", state.users],
            }, "status")
            if status not in ("Pending", "Queued", "Applying"):
                return status
            time.sleep(0.5)
        raise RuntimeError("Timed out waiting for the committed ERP decision.")
    if request["command"] == "taskSubject" and state.corporate:
        frappe.db.rollback()
        return frappe.db.get_value("Task", state.task, "subject")
    if request["command"] == "raceTaskSubject" and state.corporate:
        frappe.db.rollback()
        return frappe.db.get_value("Task", state.delete_task, "subject")
    if request["command"] == "deleteTaskExists" and state.corporate:
        frappe.db.rollback()
        return bool(frappe.db.exists("Task", state.delete_task))
    if request["command"] == "login":
        if request["index"] == "settings" and state.settings_login:
            return state.settings_login
        import requests
        root = "http://localhost:8000"
        if request["index"] not in (0, 1):
            raise RuntimeError("The browser login requires the local fixture.")
        user = state.users[request["index"]]
        # Log in through the normal HTTP endpoint without putting a password in a Cypress command log.
        with requests.Session() as client:
            client.trust_env = False
            response = client.post(root.rstrip("/") + "/api/method/login", data={"usr": user, "pwd": state.password},
                                   timeout=(10, 120), allow_redirects=False)
            if response.status_code != 200 or not client.cookies.get("sid"):
                try:
                    error_type = response.json().get("exc_type")
                except ValueError:
                    error_type = None
                detail = f" ({error_type})" if error_type and error_type.isidentifier() else ""
                raise RuntimeError(f"Synthetic employee login failed with HTTP {response.status_code}{detail}")
            cookies = {key: value for key, value in client.cookies.items()
                       if key in {"sid", "user_id", "full_name", "system_user", "user_image"}}
        return {"user": user, "cookies": cookies}
    source, text = request.get("source"), request.get("text")
    deadline = time.monotonic() + (620 if state.corporate else 120)
    while time.monotonic() < deadline:
        frappe.db.rollback()
        if not source and text:
            source = frappe.db.get_value("Raven Message", {
                "owner": state.users[0], "content": text, "channel_id": state.dms[0],
            })
        event_id = frappe.db.get_value(EVENT, {
            "agent": state.agent, "source_message": source, "requester_user": ["in", state.users],
        }) if source else None
        if event_id:
            event = frappe.get_doc(EVENT, event_id)
            if event.status in ("Denied", "Failed", "Uncertain"):
                raise RuntimeError("Unexpected event state: " + event.status)
            if event.status == "Delivered":
                message = frappe.get_doc("Raven Message", event.reply_message)
                provider, status = frappe.db.get_value("Agent Run", event.huf_run, ["provider", "status"])
                action_ids = frappe.get_all("Dinext AI Action", filters={"source_event": event.name}, pluck="name")
                receipt = {"source": source, "reply": message.name, "notice": event.status_message, "actions": action_ids,
                        "run": event.huf_run, "conversation": event.huf_conversation, "replyChannel": message.channel_id,
                        "sharedContent": message.content, "runProvider": provider, "runStatus": status,
                        "quoted": frappe.db.get_value("Raven Message", source, "linked_message")}
                if state.corporate:
                    from dinext_huf_raven.tests.corporate_acceptance import proposal_attempts, query_proof

                    receipt["queryRead"] = query_proof(state, event)
                    receipt["proposalAttempts"] = proposal_attempts(event)
                return receipt
        time.sleep(0.5)
    raise RuntimeError("Timed out waiting for a committed Raven reply from the local queues.")


def _serve_browser():
    def stop(signum, frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    frappe.init(site="localhost")
    frappe.connect()
    try:
        browser_fixture = fixture
        if os.environ.get("DINEXT_RAVEN_CORPORATE") == "1":
            from dinext_huf_raven.tests.corporate_acceptance import fixture as browser_fixture
        if os.environ.get("DINEXT_RAVEN_DMS") == "1":
            from dinext_huf_raven.tests.dms_acceptance import fixture as browser_fixture
        with browser_fixture() as state:
            for line in sys.stdin:
                request = json.loads(line)
                if request["command"] == "close":
                    break
                try:
                    result = {"result": _browser_request(state, request)}
                except Exception as error:
                    result = {"error": str(error)}
                print("DINEXT_QA " + json.dumps(result), flush=True)
    finally:
        frappe.destroy()


if __name__ == "__main__":
    _serve_browser()
