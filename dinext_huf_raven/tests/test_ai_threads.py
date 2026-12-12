"""Routing, list membership and shared status without a running site."""

from contextlib import nullcontext
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from dinext_huf_raven import bots, progress, raven_context as routing, threads


def _mention(*names):
    return frappe._dict(
        message_type="Text", name="thread", owner="originator",
        mentions=[frappe._dict(user=name) for name in names],
        text=" ".join(f'<span data-type="userMention" data-id="{name}">@agent</span>' for name in names),
    )


class TestThreadAddressing(TestCase):
    def setUp(self):
        self.channel = frappe._dict(name="thread")
        self.root = frappe._dict(name="channel")
        self.origin = _mention("first")
        self.message = frappe._dict(message_type="Text", creation="2026-01-02")
        for obj, attr, value in (
            (frappe, "db", Mock(get_value=Mock(return_value=None))),
            (frappe, "get_all", Mock(return_value=[])),
            (bots, "managed_users", lambda candidates: candidates & {"first", "second"}),
            (bots, "raven_user_for_bot", lambda name: name),
        ):
            target = patch.object(obj, attr, value)
            target.start()
            self.addCleanup(target.stop)

    def recipient(self, message=None, reply=None):
        quoted = frappe._dict(bot="second") if reply else None
        return routing._recipient(message or self.message, self.channel, self.root,
                                  self.origin, quoted, reply, "reader")

    def test_recipient_priority_and_panel_without_previous_event(self):
        self.assertEqual(self.recipient(), "first")
        self.assertEqual(routing._thread_assistant(None, self.channel, self.origin, self.root), "first")
        self.assertEqual(self.recipient(reply=frappe._dict(raven_bot="second")), "second")
        self.assertEqual(self.recipient(_mention("first"), frappe._dict(raven_bot="second")), "first")
        self.assertIsNone(self.recipient(_mention("first", "second")))
        frappe.db.get_value.return_value = "second"
        self.assertEqual(self.recipient(), "second")

    def test_several_prior_agents_require_addressing_in_an_unbound_thread(self):
        frappe.get_all.return_value = ["first", "second"]
        self.assertIsNone(self.recipient())
        self.assertEqual(self.recipient(_mention("second")), "second")

    def test_no_implicit_recipient_from_forward_quote_text_ambiguous_or_bot(self):
        for origin in (
            _mention("first", "second"), _mention("human"),
            _mention("first").update(is_forwarded=1), _mention("first").update(is_bot_message=1),
            _mention("first").update(text="@first"), _mention("first").update(mentions=[]),
            *(_mention("first").update(text=f"<{tag}>{self.origin.text}</{tag}>")
              for tag in ("blockquote", "pre", "code")),
        ):
            with self.subTest(origin=origin):
                self.origin = origin
                self.assertIsNone(self.recipient())

    def test_mine_is_an_exact_search_token(self):
        self.assertEqual(threads._search("plans IS:mine now"), (True, "plans now"))
        self.assertEqual(threads._search("is:mine"), (True, ""))
        self.assertEqual(threads._search("is:minefield"), (False, "is:minefield"))
        self.assertEqual(threads._search(None), (False, None))

    def test_evidence_tied_to_active_agent_parent_and_origin(self):
        rows = [frappe._dict(name=i, channel_id="group") for i in ("prompt", "answer", "thread")]
        first = dict(raven_bot="bot", agent="agent", root_channel="group", requester_user="author")
        turns = [
            frappe._dict(first, channel_id="group", source_message="prompt", reply_message="answer"),
            frappe._dict(first, channel_id="thread", requester_user="reader"),
            frappe._dict(first, channel_id="thread", requester_user="other", root_channel="other"),
            frappe._dict(first, channel_id="group", source_message="prompt", agent="disabled", requester_user="other"),
        ]
        with patch.object(frappe, "get_all", return_value=turns) as get:
            found = threads._evidence(rows, {"bot": ("profile", "agent")})
            self.assertEqual(get.call_args.kwargs["filters"]["status"], ["!=", "Denied"])
        self.assertEqual(found["prompt"], {("profile", "author")})
        self.assertEqual(found["answer"], {("profile", "author")})
        self.assertEqual(found["thread"], {("profile", "reader")})

    def test_lost_agent_access_blocks_thread_even_with_mentions(self):
        row = frappe._dict(name="thread", channel_id="group", text="userMention")
        with patch.object(frappe, "session", frappe._dict(user="reader")), \
             patch.object(frappe, "has_permission", return_value=True), \
             patch.object(frappe, "get_doc") as lookup:
            self.assertEqual(list(threads._visible_page([row], {}, False)), [])
            lookup.assert_not_called()


class TestSharedProgress(TestCase):
    def setUp(self):
        self.row = frappe._dict(name="turn", status="Running", channel_id="thread",
                                requester_user="author", raven_bot="bot", response="confidential")

        def get_value(doctype, *args, **kwargs):
            return {"Raven Channel": frappe._dict(is_ai_thread=0, is_archived=0),
                    "User": "en", "Raven Bot": "profile"}[doctype]

        self.db = Mock(get_value=get_value)
        self.cache = Mock()
        self.cache.lock.side_effect = lambda *a, **k: nullcontext()
        self.cache.get_value.side_effect = lambda key, expires: [self.row] if ":room:" in key else None
        self.send = Mock()
        self.real_live = progress._live
        self.live = Mock(return_value=[self.row])
        for obj, attr, value in (
            (frappe, "db", self.db), (frappe, "cache", self.cache),
            (frappe, "publish_realtime", self.send), (progress, "_live", self.live),
            (progress, "_", lambda text, lang: text),
        ):
            target = patch.object(obj, attr, value)
            target.start()
            self.addCleanup(target.stop)

    def test_committed_room_and_parallel_completion(self):
        progress.changed(self.row)
        self.send.assert_not_called()
        callback = self.db.after_commit.add.call_args.args[0]
        self.live.return_value = [self.row, self.row]
        callback()
        self.send.assert_called_once_with("ai_event", {
            "channel_id": "thread", "text": "Processing several requests…"
        }, room="doc:Raven Channel/thread")
        self.live.return_value = [self.row]
        self.cache.get_value.side_effect = lambda key, expires: "voice"
        callback()
        self.send.assert_called_with("ai_event", {
            "channel_id": "thread", "bot": "profile", "text": "Recognizing speech…",
        }, room="doc:Raven Channel/thread")
        self.live.return_value = []
        callback()
        self.send.assert_called_with("ai_event_clear", {"channel_id": "thread"}, room="doc:Raven Channel/thread")

    def test_stage_allowlist_and_exception_recovery(self):
        self.cache.get_value.side_effect = lambda key, expires: [self.row] if ":room:" in key else self.row.response
        self.assertEqual(progress._payload("thread", [self.row])[1]["text"], "Processing the request…")
        with self.assertRaises(ValueError), progress.tool(self.row, "documents"):
            raise ValueError(self.row.response)
        phases = [call.args[1] for call in self.cache.set_value.call_args_list]
        self.assertEqual(phases, ["documents", "answer"])
        self.assertNotIn(self.row.response, str(self.send.call_args_list))

    def test_restore_does_not_broadcast_or_bypass_channel_access(self):
        with patch.object(frappe, "session", frappe._dict(user="reader")), \
             patch.object(frappe, "has_permission", side_effect=[False, True]):
            progress.restore("thread")
            self.send.assert_not_called()
            progress.restore("thread")
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(self.send.call_args.kwargs["room"], "user:reader")

    def test_unavailable_transport_does_not_fail_processing(self):
        self.cache.lock.side_effect = ConnectionError("internal detail")
        with patch.object(frappe, "logger") as logger:
            progress.stage(self.row, "records")
            self.send.assert_not_called()
            self.assertNotIn("internal detail", str(logger.mock_calls))

    def test_idle_window_cannot_clear_a_concurrently_queued_request(self):
        self.cache.get_value.side_effect = lambda key, expires: None
        progress._publish("thread", viewer="reader")
        self.live.assert_not_called()
        self.send.assert_not_called()

    def test_refresh_failure_does_not_prevent_recovery(self):
        with patch.object(frappe, "get_all", side_effect=RuntimeError), patch.object(frappe, "logger"), \
             patch.object(progress, "now_datetime") as clock:
            progress.refresh_rooms()
            clock.assert_called_once()

    def test_stale_stage_does_not_resurrect_a_finished_request(self):
        self.cache.get_value.side_effect = lambda key, expires: []
        progress.stage(self.row, "documents")
        self.send.assert_not_called()

    def test_pending_stop_clears_after_commit_and_protects_the_owner(self):
        from dinext_huf_raven import chat
        self.row.update(status="Pending", agent="agent")
        scope = frappe._dict(user="author", channel=frappe._dict(name="thread"),
                             agent=frappe._dict(name="agent"), bot=frappe._dict(name="bot"))
        with patch.object(frappe, "get_doc", return_value=self.row), \
             patch.object(chat, "_", side_effect=lambda text: text), \
             patch.object(routing, "_", side_effect=lambda text: text):
            with self.assertRaises(frappe.PermissionError):
                chat._stop(frappe._dict(scope, user="other"), {"event": "turn"})
            self.db.set_value.assert_not_called()
            self.assertEqual(chat._stop(scope, {"event": "turn"}), {"status": "cancelled"})
        self.assertEqual(self.db.set_value.call_args.args[2]["status"], "Denied")
        self.send.assert_not_called()
        self.live.return_value = []
        self.db.after_commit.add.call_args.args[0]()
        self.send.assert_called_once_with("ai_event_clear", {"channel_id": "thread"}, room="doc:Raven Channel/thread")

    def test_failed_or_rejected_requests_are_not_left_active(self):
        from dinext_huf_raven import bridge
        for status in ("Failed", "Denied", "Uncertain", "Delivered"):
            with self.subTest(status=status):
                self.send.reset_mock()
                self.live.return_value = []
                bridge._update(self.row, status=status)
                self.send.assert_not_called()
                self.db.after_commit.add.call_args.args[0]()
                self.send.assert_called_once_with("ai_event_clear", {"channel_id": "thread"},
                                                  room="doc:Raven Channel/thread")

    def test_recovery_excludes_stale_work_and_delivered_decision_cards(self):
        from datetime import datetime, timedelta
        from dinext_huf_raven import bridge
        now = datetime(2026, 12, 12, 10, 0)
        with patch.object(progress, "now_datetime", return_value=now), patch.object(frappe, "get_all") as get:
            # Exercise the production predicate independently of the mocked transport.
            self.real_live("thread")
        filters = get.call_args.kwargs["filters"]
        self.assertEqual(filters["channel_id"], "thread")
        self.assertEqual(set(filters["status"][1]), {"Pending", "Running", "Ready"})
        self.assertEqual(filters["modified"], [">=", now - timedelta(seconds=bridge.JOB_TIMEOUT + 90)])
