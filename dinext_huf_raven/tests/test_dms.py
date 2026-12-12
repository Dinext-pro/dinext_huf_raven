"""Contract tests with no site or DMS dependency."""
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from dinext_huf_raven import dms_scope as scope
from dinext_huf_raven import dms_search as search
from dinext_huf_raven import dms_cards as cards
from dinext_huf_raven import registry


class TestScope(TestCase):
    def test_assignment(self):
        agent = frappe._dict(agent_tool=[frappe._dict(tool="assigned")])
        with patch.object(frappe, "db", Mock()) as db:
            db.get_value.return_value = "assigned"
            self.assertTrue(scope.assigned(agent))
            agent.agent_tool.clear()
            self.assertFalse(scope.assigned(agent))
        self.assertNotIn(scope.TOOL, [t["tool_name"] for t in registry.DEFAULT_TOOLS])
        self.assertEqual([scope.TOOL], [t["tool_name"] for t in registry.TOOLS if t["tool_name"] == scope.TOOL])

    def test_union(self):
        rows = [frappe._dict(agent="first", company="A", category="Policy"),
                frappe._dict(agent="first", folder="home/b", folder_creation="date"),
                frappe._dict(agent="second", company="B")]
        self.assertEqual(scope.rules("first", rows), [
            {"company":"A","category":"Policy"},
            {"folder_mode":True,"folder":"home/b","folder_creation":"date"}])
        self.assertEqual(scope.rules("second", rows), [{"company":"B"}])
        self.assertEqual(scope.rules("third", rows), [{}])
        self.assertTrue(scope.matches({"company":"A","category":"Policy"}, "A","Policy"))
        self.assertFalse(scope.matches({"company":"A","category":"Policy"}, "A","Other"))

    def test_only_real_author_links(self):
        m = frappe._dict(text='<a href="/app/dinext-document-revision/rev%201">here</a>', content="here")
        self.assertEqual(scope.pinned_id(m), "rev 1")
        m.text = '<blockquote><a href="/app/dinext-document-revision/fake">link</a></blockquote>'
        self.assertIsNone(scope.pinned_id(m))
        m.text = '<a href="https://elsewhere.invalid/app/dinext-document-revision/fake">link</a>'
        with patch.object(scope, "get_url", return_value="http://localhost:8000"):
            self.assertIsNone(scope.pinned_id(m))
        m.text = "/app/dinext-document-revision/old"
        m.is_forwarded = 1
        self.assertIsNone(scope.pinned_id(m))

    def test_preserve_file_boundary(self):
        from dinext_huf_raven import analytics
        with patch.object(frappe, "get_doc", return_value=frappe._dict(custom_dinext_is_dms=1)):
            with self.assertRaises(frappe.PermissionError):
                analytics._file_bytes(None, "original")


class TestSearch(TestCase):
    def setUp(self):
        import sys

        self.engine = Mock()
        self.engine.configured.return_value = True
        modules = patch.dict(sys.modules, {"dinext_dms": SimpleNamespace(semantic=self.engine)})
        modules.start()
        self.addCleanup(modules.stop)
        self.current = {"revision": "doc A", "effective": True, "page": 1, "content": "alpha", "score": 0.6}
        self.other = dict(self.current, revision="doc B", score=0.9)

    def test_rank_deduplicate_and_limit_across_scopes(self):
        self.engine.retrieve.side_effect = [[self.current], [self.other, self.current]]
        mode, rows = search.retrieve("project", [{}, {}], None, {}, 2, [])
        self.assertEqual((mode, rows), ("semantic", [self.other, self.current]))
        self.engine.retrieve_text.assert_not_called()

    def test_text_fallback_only_for_empty_or_disabled(self):
        self.engine.retrieve.return_value = []
        self.engine.retrieve_text.return_value = [self.current, dict(self.other, effective=False)]
        for configured in (True, False):
            with self.subTest(configured=configured):
                self.engine.configured.return_value = configured
                mode, rows = search.retrieve("project", [{}], None, {}, 1, [])
                self.assertEqual((mode, rows), ("text", [self.current]))
        self.assertEqual(self.engine.retrieve.call_count, 1)
        self.engine.configured.return_value = True
        self.engine.retrieve.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            search.retrieve("project", [{}], None, {}, 3, [])
        self.assertEqual(self.engine.retrieve_text.call_count, 2)

    def test_folder_cannot_widen_scope(self):
        self.engine.folder_scope.side_effect = lambda a: {"A": {1, 2}, "B": {2}, "C": {3}}[a["folder"]]
        with patch.object(scope, "rules", return_value=[{"folder": "A", "company": "user"}]):
            self.assertEqual(list(scope.areas("agent", {"folder": "B"})), [{"folder": "B", "company": "user"}])
            self.assertEqual(list(scope.areas("agent", {"folder": "C"})), [])

    def test_document_status_cannot_be_chosen_by_model(self):
        for arg in ("user", "agent", "filters", "scope", "revision", "pinned", "ignore_permissions"):
            with self.subTest(override=arg), patch.object(search.bridge, "current_event"), \
                    patch.object(search.bridge, "authorize_event"), patch.object(scope, "available", return_value=True), \
                    patch.object(search, "isolated") as run, patch.object(search, "denied", side_effect=frappe.PermissionError):
                with self.assertRaises(frappe.PermissionError):
                    search.search("which policy", **{arg: "fake"})
                run.assert_not_called()

    def test_timeout_does_not_expose_provider_text(self):
        with patch.object(search.bridge, "current_event"), patch.object(search.bridge, "authorize_event"), \
                patch.object(scope, "available", return_value=True), patch.object(search, "_prior", return_value=[]), \
                patch.object(search, "isolated", side_effect=TimeoutError("secret")), \
                patch.object(frappe, "logger"), patch.object(search, "_", side_effect=str), \
                patch.object(search.bridge, "track_business_read") as saved:
            result = search.search("policy")
            self.assertEqual(result["status"], "error")
            self.assertNotIn("secret", json.dumps(result))
            saved.assert_called_once()

    def test_no_dms_installed(self):
        with patch.object(frappe, "get_installed_apps", return_value=[]):
            self.assertFalse(scope.available(frappe._dict(agent_tool=[1])))

    def test_history_denies_partial_source_access(self):
        check = {"selection": {}, "sources": [{"revision": "one"}, {"revision": "two"}]}
        with patch.object(frappe, "get_installed_apps", return_value=["dinext_dms"]), \
                patch.object(scope, "can_use", return_value=True), patch.object(scope, "assigned", return_value=True), \
                patch("dinext_huf_raven.bots.bot_for_agent", return_value=True), patch.object(frappe, "get_doc"), \
                patch.object(scope, "in_area", side_effect=[True, False]), patch.object(scope, "areas", return_value=[{}]):
            self.assertFalse(scope.recheck(check, "agent"))

    def test_do_not_share_personal_data_with_document_answer(self):
        checks = {"reads": [{"module": "dms", "sources": [1]}], "dms_shareable": True}
        self.assertTrue(cards.shareable(None, checks))
        for field in ("fork", "artifacts"):
            self.assertFalse(cards.shareable(None, dict(checks, **{field: "private"})))
        self.assertFalse(cards.shareable(None, dict(checks, dms_shareable=False)))
        checks["reads"].append({"module": "analytics"})
        self.assertFalse(cards.shareable(None, checks))

    def test_card_keeps_identifiers_when_removing_markdown_emphasis(self):
        self.assertEqual(cards.clean("**QA_TEST_1** [SOURCE 2]", [{"number": 2}]), "QA_TEST_1 [2]")

    def test_reference_spoofing(self):
        answer = "Alpha [SOURCE 1] [SOURCE 9] [fake](/app/fake) https://outside.invalid"
        visible = cards.clean(answer, [{"number": 1}])
        self.assertIn("Alpha [1]", visible)
        for text in ("9", "/app/", "https:", "outside.invalid"):
            self.assertNotIn(text, visible)

    def test_conflicting_project_or_revision_cannot_widen_request(self):
        import sys
        mod = SimpleNamespace(semantic=self.engine, catalog=Mock(),
                              constants=SimpleNamespace(DOCUMENT="Document", REVISION="Revision"))
        message = frappe._dict(link_doctype="Project", link_document="Alpha")
        route = frappe._dict(message=message, context_messages=[])
        with patch.dict(sys.modules, {"dinext_dms": mod}):
            with self.assertRaises(scope.Clarify):
                scope.selection(route, None, "Project", "Beta")
            message.update(link_doctype="Revision", link_document="old", text="<p>" + scope.REVISION_PATH + "current</p>")
            with self.assertRaises(scope.Clarify):
                scope.selection(route, None, None, None)

    def test_bound_and_reregistered_erp_files_are_not_generic_inputs(self):
        import sys
        doc = frappe._dict(custom_dinext_is_dms=0)
        origin = Mock()
        origin.attached_document.return_value = None
        origin.registered_documents.return_value = iter(["registered"])
        with patch.dict(sys.modules, {"dinext_dms.attachment_sources": origin}), \
                patch.object(frappe, "get_installed_apps", return_value=["dinext_dms"]):
            self.assertTrue(scope.managed_file(doc))
            origin.attached_document.return_value = ("document", "version")
            self.assertTrue(scope.managed_file(doc))

    def test_evidence_cannot_propose_mutations(self):
        from dinext_huf_raven import actions

        event = frappe._dict(access_checks=json.dumps({"reads": [{"module": "dms", "sources": [{"number": 1}]}]}))
        with patch.object(search.bridge, "current_event", return_value=event), \
                patch.object(actions, "deny", side_effect=frappe.PermissionError), \
                patch.object(actions, "_prepare") as prepare:
            with self.assertRaises(frappe.PermissionError):
                actions.propose("delete", "Task", name="example")
            prepare.assert_not_called()

    def test_inactive_huf_suboptions_are_not_personal_memory(self):
        agent = frappe._dict(enable_memory_search_tool=1, inject_conversation_data=1, agent_tool=[])
        self.assertTrue(cards.attributable(agent))
        for setting in ("enable_memory", "enable_conversation_data", "agent_knowledge", "agent_mcp_server"):
            with self.subTest(setting=setting):
                self.assertFalse(cards.attributable(frappe._dict(agent, **{setting: 1})))

    def test_prompt_evidence_removed_from_visible_history(self):
        self.assertEqual(search.visible_prompt("Question" + search.INSTRUCTION), "Question")
        self.assertEqual(search.visible_prompt("Question" + search.EVIDENCE + "hidden"), "Question")

    def test_historical_and_working_pins_only_on_explicit_link(self):
        import sys
        fake = SimpleNamespace(semantic=self.engine, catalog=Mock(),
                               constants=SimpleNamespace(DOCUMENT="Document", REVISION="Revision"))
        self.engine.parse_filters.side_effect = lambda selected: selected
        self.engine.folder_scope.return_value = None
        quoted = frappe._dict(link_doctype="Revision", link_document="other")
        msg = frappe._dict()
        route = frappe._dict(message=msg, context_messages=[quoted])
        with patch.dict(sys.modules, {"dinext_dms": fake}), patch.object(frappe, "session", frappe._dict(user="a")):
            self.assertIsNone(scope.selection(route, None, None, None)[1])
            for version in ("archive", "working"):
                msg.text = "<p>" + scope.REVISION_PATH + version + "</p>"
                self.assertEqual(scope.selection(route, None, None, None)[1], version)
                self.engine.retrieve.return_value = [dict(self.current, effective=False, revision=version)]
                with patch.object(scope, "in_area", return_value=True):
                    self.assertEqual(search.retrieve("?", [{}], {"revision": version}, {}, 1, [])[1][0]["revision"],
                                     version)

    def test_moved_document_scope_rechecked_on_every_view(self):
        self.engine.folder_scope.return_value = {"previous/folder"}
        self.engine.readable.return_value = False
        import sys
        fake = SimpleNamespace(semantic=self.engine, constants=Mock(), catalog=Mock())
        row = {"document": "record", "revision": "moved"}
        with patch.dict(sys.modules, {"dinext_dms": fake}):
            self.assertFalse(scope.in_area(row, {}))
        self.engine.readable.assert_called_once_with(row, {"previous/folder"})

    def test_no_evidence_and_unavailable_service_override_ungrounded_model_text(self):
        event = frappe._dict(name="source")
        with patch.object(frappe, "db", Mock()) as db, patch.object(search, "_", side_effect=str):
            outcomes = []
            for status in ("empty", "error", "clarify"):
                db.get_value.return_value = json.dumps({
                    "reads": [{"module": "dms", "sources": [], "status": status, "selection": {}}]
                })
                text = cards.response(event, "unverified claim [SOURCE 1]")
                self.assertEqual(text, search._message(status))
                self.assertNotIn("unverified", text)
                outcomes.append(text)
            self.assertEqual(len(set(outcomes)), 3)

    def test_ambiguous_document_titles_require_a_choice(self):
        import sys

        catalog = Mock()
        catalog.list_documents.return_value = {"items": [
            {"document": "a", "name": "v1", "title": "Same"},
            {"document": "b", "name": "v2", "title": "Same"},
        ], "next": None}
        self.engine.folder_scope.return_value = None
        fake = SimpleNamespace(semantic=self.engine, catalog=catalog)
        with patch.dict(sys.modules, {"dinext_dms": fake}):
            with self.assertRaises(scope.Clarify):
                scope.resolve_document("Same", [{}])
            self.assertEqual(scope.resolve_document("a", [{}]), "v1")

    def test_unavailable_source_invalidates_history_even_when_uncited(self):
        event = frappe._dict(name="previous", agent="agent", access_checks=json.dumps({"reads": [{
            "module": "dms", "sources": [{"number": 1}, {"number": 2}], "selection": {},
        }]}))
        with patch.object(frappe, "flags", frappe._dict()), patch.object(scope, "recheck", return_value=False), \
                patch.object(search.bridge, "denied", side_effect=frappe.PermissionError):
            with self.assertRaises(frappe.PermissionError):
                search.bridge._check_reads(event)

    def test_reopening_a_fork_checks_parent_before_reusing_evidence(self):
        event = frappe._dict(name="child", requester_user="author", access_checks='{"fork":"source"}')
        with patch.object(search.bridge, "authorize_event"), \
                patch("dinext_huf_raven.chat_scope.conversation_for", side_effect=frappe.PermissionError) as check:
            with self.assertRaises(frappe.PermissionError):
                search.bridge._check_reads(event)
            self.assertEqual(check.call_args.args[1], "source")

    def test_short_title_requires_a_unique_whole_phrase_inside_visible_catalog(self):
        import sys

        catalog = Mock()
        fake = SimpleNamespace(semantic=self.engine, catalog=catalog)
        self.engine.folder_scope.return_value = None
        page = {"items": [{"document": "id", "name": "a", "title": "Положение «Северный маяк»"}], "next": None}
        catalog.list_documents.return_value = page
        with patch.dict(sys.modules, {"dinext_dms": fake}):
            self.assertEqual(scope.resolve_document("северный маяк", [{"category": "regulations"}]), "a")
            self.assertEqual(catalog.list_documents.call_args.kwargs["category"], "regulations")
            with self.assertRaises(scope.Clarify):
                scope.resolve_document("мая", [{}])
            page["items"].append({"document": "second", "name": "b", "title": "План Северный маяк"})
            with self.assertRaises(scope.Clarify):
                scope.resolve_document("северный маяк", [{}])
            self.assertEqual(scope.resolve_document("План Северный маяк", [{}]), "b")


class TestAcceptanceRuntime(TestCase):
    def test_refuse_another_worker_or_a_busy_sibling_queue(self):
        from dinext_huf_raven.tests import dms_acceptance as qa

        worker = Mock(pid=41)
        worker.queue_names.return_value = ["site:long", "site:default"]
        queues = {name: Mock(count=0, started_job_registry=Mock(count=0)) for name in worker.queue_names()}
        for name, queue in queues.items():
            queue.name = name
        stale = Mock(pid=None)
        with (patch("rq.Worker.all", return_value=[worker, stale]) as workers,
              patch("rq.queue.Queue", side_effect=lambda name, **_: queues[name]),
              patch("dinext_huf_raven.tests.corporate_voice._service",
                    side_effect=lambda _, action, *args: "active" if action == "is-active" else "41")):
            queue = queues["site:long"]
            self.assertEqual(qa._idle_worker("site.service", queue), "41")
            worker.pid = 42
            with self.assertRaises(RuntimeError):
                qa._idle_worker("site.service", queue)
            worker.pid = 41
            queues["site:default"].started_job_registry.count = 1
            with self.assertRaises(RuntimeError):
                qa._idle_worker("site.service", queue)
            queues["site:default"].started_job_registry.count = 0
            second = Mock(pid=43)
            second.queue_names.return_value = ["site:long"]
            workers.return_value = [worker, second]
            with self.assertRaises(RuntimeError):
                qa._idle_worker("site.service", queue)
