"""Run with bench --site localhost execute dinext_huf_raven.tests.threads_acceptance.run."""

from html import escape
from secrets import token_hex

import frappe
from raven.api.raven_message import send_message_with_attachments
from raven.api.threads import create_thread

from dinext_huf_raven import bridge, chat, threads
from dinext_huf_raven.raven_context import EVENT
from dinext_huf_raven.tests import acceptance as qa, corporate_acceptance as corporate


def _send(room, label, profile=None):
    prefix = f'<span data-type="userMention" data-id="{escape(profile)}">@QA</span> ' if profile else ""
    return send_message_with_attachments(
        room, content=f"<p>{prefix}{escape(label)}</p>", client_id=token_hex(16), send_silently=True,
    )[-1].name


def _create(room, label, profile=None):
    root = _send(room, label, profile)
    assert create_thread(root)["thread_id"] == root
    return root


def _list(text, **filters):
    return [row.name for row in threads.get_all_threads(content=text, is_ai_thread=1, **filters)]


def _check(state):
    alice, bob = state.users
    bot = frappe.get_doc("Raven Bot", state.bot)
    token = "RQA" + state.tag
    group = state.channel
    shared = {"workspace": state.workspace, "channel_id": group}
    with bridge.employee_context(alice):
        roots = [_create(group, token + "-page-" + str(i), bot.raven_user) for i in range(12)]
        first, rest = (_list(token + "-page", start_after=i, **shared) for i in (0, 10))
        assert len(first) == 10 and len(rest) == 2 and set(first + rest) == set(roots)
        assert _list("is:mine " + token + "-page", limit=20) == first + rest
        assert not _list(token, channel_id=state.dms[0])
        dm = _create(state.dms[0], token + "-private")
        assert _list(token + "-private") == [dm]
        assert chat.window(dm)["enabled"]
        # The bot's database owner is the requester. The reply is still unread.
        reply = bot.send_message(group, text=f"<p>{token}-answer</p>")
        frappe.db.set_value(EVENT, {"source_message": roots[0]}, {"status": "Delivered", "reply_message": reply})
        create_thread(reply)
        assert _list("is:mine " + token + "-answer") == [reply]
        assert chat.window(reply)["enabled"]
        ordinary = _create(group, token + "-ordinary")
        assert not _list(token + "-ordinary")
        native = _create(group, token + "-native")
        frappe.db.set_value("Raven Channel", native, "is_ai_thread", 1)
        assert _list(token + "-native") == [native]
        assert ordinary in [row.name for row in threads.get_all_threads(content=token + "-ordinary")]
        assert ordinary not in _list(token, limit=30)
        unbound = _create(group, token + "-unbound", bot.raven_user)
        # Reproduce a mention for which no ingress event exists, in this transaction only.
        frappe.db.delete(EVENT, {"source_message": unbound, "requester_user": alice})
        assert chat.window(unbound)["enabled"]
        follow = _send(unbound, "A fresh question")
        assert qa._event(follow).requester_user == alice
        assert not frappe.db.exists(EVENT, {"source_message": unbound})
        assert state.agent == qa._event(follow).agent
        # A standalone transcription is not a request even though the same bot posted it.
        transcript = bot.send_message(group, text=f"<p>{token}-transcript</p>")
        create_thread(transcript)
        assert not _list(token + "-transcript")
        # A discussion that started between people can later include an assistant.
        inside = _create(group, token + "-inside")
        qa._member(inside, bot.raven_user)
        assert not _list(token + "-inside")
        _send(inside, "A question inside a thread", bot.raven_user)
        assert _list("is:mine " + token + "-inside") == [inside]
        assert chat.window(inside)["enabled"]
        request = _send(roots[1], "Unread check")
        response = bot.send_message(roots[1], text="<p>QA reply</p>")
        frappe.db.set_value(EVENT, {"source_message": request}, {"status": "Delivered", "reply_message": response})
        member = {"channel_id": roots[1], "user_id": alice}
        frappe.db.set_value("Raven Channel Member", member, "last_visit", "2001-01-01")
        pending = threads.get_unread_threads(thread_id=roots[1])
        assert len(pending) == 1 and pending[0].unread_count == 1, pending
        assert _list(token + "-page", only_show_unread=True, **shared) == [roots[1]]
        frappe.db.set_value("Raven Channel Member", member, "last_visit", frappe.utils.now_datetime())
        assert not threads.get_unread_threads(thread_id=roots[1])
    with bridge.employee_context(bob):
        assert set(_list(token + "-page", limit=20, **shared)) == set(roots)
        assert not _list("is:mine " + token, **shared)
        assert not _list(token + "-private")
        assert not _list(token + "-native")
        assert not _list(token + "-transcript")
        frappe.db.delete("Raven Channel Member", {"channel_id": group, "user_id": bob})
        assert not _list(token, **shared)
    with bridge.employee_context(alice):
        frappe.db.set_value("Raven Channel", roots[2], "is_archived", 1)
        assert roots[2] not in _list(token + "-page", limit=20)
        frappe.db.delete("Raven Channel Member", {"channel_id": roots[3], "user_id": bot.raven_user})
        assert roots[3] not in _list(token + "-page", limit=20)
    return dict(pages=[10, 2], mine=True, shared=True, native=True, private=True, unread=True,
                answer=True, inside=True, unbound=True, ordinary=True, transcript=True, revoked=True)


def run():
    # Keep every test thread and all its after_commit jobs in a rollback-only transaction.
    with corporate.fixture() as state:
        try:
            return _check(state)
        finally:
            frappe.db.rollback()
