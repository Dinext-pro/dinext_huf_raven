"""Rebuild revision links from verified DMS records, never model-provided URLs."""
from collections import defaultdict
import json
import re

import frappe
from frappe import _

from dinext_huf_raven.dms_search import _message

_MARKER = re.compile(r"\[(?:SOURCE\s+)?(\d{1,8})\]", re.I)
_LINK = re.compile(r"\[([^\]\n]+)\]\([^\n)]*\)|(?:https?://|/app/|/private/|/files/)\S+", re.I)


def reads(checks):
    return [read for read in checks.get("reads", ()) if read.get("module") == "dms"]


def clean(text, sources):
    """Keep local citations unambiguous. Card text is rendered as plain text."""
    valid = {src["number"] for src in sources}
    def replace(match):
        n = int(match[1])
        return f"[{n}]" if n in valid else ""
    visible = _MARKER.sub(replace, _LINK.sub(lambda m: m[1] or "", text or ""))
    # Raven displays this field verbatim. Keep underscores and other identifier characters.
    return re.sub(r"\*\*([^*\n]+)\*\*", r"\1", visible).strip()


def follow_up(event, checks):
    """Reuse the most recent evidence for a follow-up answered from Huf history."""
    if not event.huf_conversation or not checks.get("dms_enabled") or checks.get("reads"):
        return []
    previous = frappe.get_all("Dinext AI Event", filters={
        "huf_conversation": event.huf_conversation, "requester_user": event.requester_user,
        "agent": event.agent, "status": "Delivered", "creation": ["<=", event.creation],
    }, pluck="access_checks", order_by="creation desc, name desc", limit=1)
    if not previous:
        return []
    inherited = [dict(read, inherited=True) for read in reads(json.loads(previous[0] or "{}"))
                 if read.get("sources")]
    if inherited:
        checks["reads"] = inherited
        frappe.db.set_value("Dinext AI Event", event.name, "access_checks", json.dumps(checks), update_modified=False)
    return inherited


def response(event, text):
    checks = json.loads(frappe.db.get_value("Dinext AI Event", event.name, "access_checks") or "{}")
    lookups = reads(checks) or follow_up(event, checks)
    if not lookups:
        return text
    sources = [src for read in lookups for src in read["sources"]]
    if not sources:
        return _message(lookups[-1]["status"])
    return clean(text, sources)


def links(checks):
    if not any(read.get("sources") for read in reads(checks)):
        return []
    from dinext_dms import constants as c, semantic
    from dinext_dms.revisions import display_state, is_published_revision

    groups = defaultdict(list)
    for read in reads(checks):
        for src in read["sources"]:
            groups[src["revision"]].append(src)
    output = []
    for revision, sources in groups.items():
        doc = frappe.get_doc(c.REVISION, revision)
        state = display_state(doc)
        if is_published_revision(doc) and frappe.db.get_value(c.DOCUMENT, doc.document, c.EFFECTIVE) == revision:
            state = "Effective"
        elif doc.sealed_at and not doc.get("publication_status"):
            state = "Superseded"
        pages = sorted({str(src["page"]) for src in sources if src["page"]})
        markers = " ".join(f'[{src["number"]}]' for src in sources)
        parts = [markers, doc.title, _("Revision {0}").format(doc.revision_number)]
        if pages:
            parts.append(_("Page {0}").format(", ".join(pages)))
        parts.append(_(state))
        ref = semantic.reference({**sources[0], "title": doc.title, "version": doc.revision_number,
                                  "content": "", "score": 0})
        output.append({"name": " · ".join(parts), "url": ref["url"]})
    return output


def shareable(turn, checks):
    """Release the default requester restriction only for attributable DMS-only turns."""
    results = reads(checks)
    if not results or not any(r["sources"] for r in results):
        return False
    if (len(results) != len(checks["reads"]) or checks.get("artifacts") or checks.get("fork")
            or not checks.get("dms_shareable")):
        return False
    return True


def attributable(agent):
    # Disallow personal memory, subagents, unrelated tools or knowledge in shared evidence.
    from dinext_huf_raven.registry import TOOLS

    if any(agent.get(field) for field in ("enable_memory", "agent_knowledge", "agent_mcp_server",
                                         "agent_skill", "allow_code_execution", "enable_conversation_data",
                                         "default_plan",
                                         "allow_remote_desktop", "allow_ssh", "enable_lazy_tools")):
        return False
    approved = {spec["tool_name"]: spec["function_path"] for spec in TOOLS}
    for row in agent.agent_tool:
        tool = frappe.get_doc("Agent Tool Function", row.tool)
        if (tool.types != "App Provided" or tool.provider_app != "dinext_huf_raven"
                or tool.tool_name not in approved or tool.function_path != approved[tool.tool_name]):
            return False
    return True
