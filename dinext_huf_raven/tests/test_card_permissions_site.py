"""Exercise a delivered Raven card against real localhost Project, File and channel permissions.

Run with bench --site localhost execute dinext_huf_raven.tests.test_card_permissions_site.run.
The test uses a process-local bot configuration and rolls back its synthetic records.
"""

import csv
import io
import json
import secrets
from contextlib import contextmanager
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import frappe
from frappe.handler import download_file
from frappe.utils.response import download_private_file
from raven.api.conversation_extensions import get_message_card
from raven.api.raven_message import send_message_with_attachments
from raven.api.search import get_search_result
from raven.notification import push_disabled
from werkzeug.exceptions import Forbidden

from dinext_huf_raven import bots, bridge, business, business_reports, cards, delivery
from dinext_huf_raven.tests import acceptance


@contextmanager
def _local_settings(config):
    get_single = frappe.get_single

    def resolve(doctype, *args, **kwargs):
        if doctype == acceptance.SETTINGS:
            return config
        return get_single(doctype, *args, **kwargs)

    with patch.object(frappe, "get_single", side_effect=resolve), patch.object(bridge, "_queue"):
        yield


def _join(workspace, channel, user):
    acceptance._insert("Raven Workspace Member", workspace=workspace, user=user)
    acceptance._member(channel, user)


def _publish(alice, bot, channel, project, marker):
    with bridge.employee_context(alice):
        source = send_message_with_attachments(
            channel, content=f'<p><span data-type="userMention" data-id="{bot}">@QA</span> Review project</p>',
            send_silently=True,
        )[-1]
        event = acceptance._event(source.name)
        bridge._update(event, status="Running")
        with bridge._event_context(event):
            result = business.query("get_document", {"doctype": "Project", "name": project.name,
                                    "fields": ["name", "project_name", "estimated_costing"]})
            cost = result["document"]["estimated_costing"]
            assert float(cost) == float(project.estimated_costing)
            columns = [{"fieldname": key} for key in ("name", "estimated_costing")]
            file = business_reports.export_report({"columns": columns, "rows": [result["document"]]}, "csv")
        bridge._update(event, status="Ready", response=marker)
    delivery.deliver_event(event.name)
    event.reload()
    assert event.status == "Delivered" and event.delivery_mode == "Card"
    return event.reply_message, file, cost


def _read_file(link):
    params = parse_qs(urlsplit(link).query, strict_parsing=True)
    assert urlsplit(link).path == "/api/method/dinext_huf_raven.cards.download"
    cards.download(message_id=params["message_id"][0], file_id=params["file_id"][0])
    return frappe.local.response.pop("filecontent")


def _shared_surfaces(channel, receipt, marker):
    message = frappe.get_doc("Raven Message", receipt)
    neutral = message.content
    assert neutral and marker not in neutral
    assert message.get_notification_message_content() == neutral
    matches = get_search_result("Message", search_text=neutral, in_channel=channel)
    assert any(row.name == receipt and row.content == neutral for row in matches), matches
    assert not get_search_result("Message", search_text=marker, in_channel=channel)
    reply = send_message_with_attachments(channel, content="<p>Quote check</p>", is_reply=True,
                                          linked_message=receipt, send_silently=True)[-1]
    quote = json.loads(frappe.db.get_value("Raven Message", reply.name, "replied_message_details"))
    assert quote["content"] == neutral and not quote["file"]


def _exercise(tag):
    check = TestCase()
    users = [f"ai-card-{tag}-{i}@example.invalid" for i in range(3)]
    alice, partial, newcomer = users
    for user in users:
        acceptance._insert("User", email=user, first_name="Card QA", language="en", send_welcome_email=0,
                           roles=[{"role": "Raven User"}, {"role": "Huf User"}])
    frappe.get_doc("User", alice).add_roles("Dinext_Project_Manager")
    frappe.get_doc("User", partial).add_roles("Projects Manager")
    template = frappe.get_doc("Agent", frappe.get_single(acceptance.SETTINGS).dictation_agent)
    agent = acceptance._insert("Agent", agent_name="Card QA " + tag, agent_modality="Text",
                               provider=template.provider, model=template.model, instructions="Synthetic card fixture.",
                               allowed_users=[{"user": alice}])
    bot = acceptance._insert("Raven Bot", bot_name="Card QA Bot " + tag, is_ai_bot=0)
    project = frappe.get_doc({"doctype": "Project", "project_name": "Card QA " + tag,
                              "project_type": frappe.db.get_value("Project Type", {}),
                              "company": frappe.db.get_value("Company", {}), "estimated_costing": 78129.37,
                              "custom_payment_scheme": frappe.db.get_value(
                                  frappe.get_meta("Project").get_field("custom_payment_scheme").options, {})})
    # Test the actual read path without starting the installation-specific Project approval workflow.
    project.name = "CARD-QA-" + tag
    project.db_insert()
    config = frappe._dict(enabled=1)
    marker = "private-erp-" + tag
    with _local_settings(config):
        acceptance._insert(
            bots.MAPPING, agent=agent.name, raven_bot=bot.name, raven_user=bot.raven_user, legacy=1,
        )
        agent.allow_chat = 1
        agent.persist_conversation = 1
        agent.save()
        with bridge.employee_context(alice):
            workspace = acceptance._insert("Raven Workspace", workspace_name="Card QA " + tag, type="Private")
            channel = acceptance._insert("Raven Channel", channel_name="card-qa", workspace=workspace.name, type="Private")
            _join(workspace.name, channel.name, bot.raven_user)
            _join(workspace.name, channel.name, partial)
        receipt, file, expected = _publish(alice, bot.raven_user, channel.name, project, marker)
        with bridge.employee_context(alice):
            full = get_message_card(receipt)
            assert full["text"] == "" and len(full["files"]) == 1
            record = full["records"][0]["fields"]
            assert record["project_name"] == project.project_name
            assert float(record["estimated_costing"]) == float(expected)
            old_link = full["files"][0]["url"]
            csv_text = _read_file(old_link).decode("utf-8-sig")
            exported = list(csv.DictReader(io.StringIO(csv_text)))
            assert exported == [{"name": project.name, "estimated_costing": str(expected)}]
        with bridge.employee_context(partial):
            limited = get_message_card(receipt)
            assert limited["text"] == "" and limited["files"] == []
            assert limited["records"] == [{"doctype": "Project", "fields": {
                "name": project.name, "project_name": project.project_name}}], limited
            with check.assertRaises(frappe.PermissionError):
                _read_file(old_link)
            _shared_surfaces(channel.name, receipt, marker)
        with bridge.employee_context(newcomer):
            with check.assertRaises(frappe.PermissionError):
                get_message_card(receipt)
        _join(workspace.name, channel.name, newcomer)
        with bridge.employee_context(newcomer):
            empty = get_message_card(receipt)
            assert empty["protected"] and not any(empty[k] for k in ("text", "records", "files"))
        frappe.get_doc("User", alice).remove_roles("Dinext_Project_Manager")
        with bridge.employee_context(alice):
            revoked = get_message_card(receipt)
            assert revoked["protected"] and not any(revoked[k] for k in ("text", "records", "files"))
            with check.assertRaises(frappe.PermissionError):
                _read_file(old_link)
            with check.assertRaises(frappe.PermissionError):
                download_file(file.file_url)
            with check.assertRaises(Forbidden):
                download_private_file(file.file_url)
    return {"full": True, "partial_field_access": True, "new_member_without_erp_access": True,
            "revoked_owner": True, "managed_download": True, "raw_download_denied": True,
            "neutral_search_quote_notification": True}


def run():
    if frappe.local.site != "localhost" or frappe.session.user != "Administrator" or not push_disabled():
        raise RuntimeError("Run on localhost as Administrator with Raven push disabled.")
    old_flags = frappe.flags.in_test, frappe.flags.mute_emails
    frappe.flags.in_test = frappe.flags.mute_emails = True
    try:
        # Creating synthetic users should not refresh the site-wide email-password reminder.
        with patch("frappe.core.doctype.user.user.ask_pass_update"):
            return _exercise(secrets.token_hex(8))
    finally:
        frappe.db.rollback()
        frappe.flags.in_test, frappe.flags.mute_emails = old_flags


class TestCardPermissionsSite(TestCase):
    def test_current_employee_project_and_managed_file_permissions(self):
        if getattr(frappe.local, "site", None) != "localhost":
            self.skipTest("Site integration requires the primary localhost bench.")
        self.assertTrue(all(run().values()))
