"""Resolve DMS selections and replay them without searching or calling a model."""
import re
from urllib.parse import unquote, urlsplit

import frappe
from bs4 import BeautifulSoup
from frappe.utils import get_url

from dinext_huf_raven.dms_settings import rows_for

TOOL = "dinext_search_dms"
REVISION_PATH = "/app/dinext-document-revision/"


class Clarify(Exception):
    """The employee must specify one document or folder."""


def assigned(agent):
    tools = {row.tool for row in agent.agent_tool or []}
    return bool(tools and frappe.db.get_value("Agent Tool Function", {
        "provider_app": "dinext_huf_raven", "tool_name": TOOL, "types": "App Provided",
        "function_path": "dinext_huf_raven.dms_search.search",
    }, "name") in tools)


def available(agent):
    return bool(getattr(agent, "agent_tool", None) and "dinext_dms" in frappe.get_installed_apps() and assigned(agent))


def rules(agent, rows=None):
    if rows is None:
        rows = rows_for(agent)
    result = []
    for row in rows:
        if row.agent != agent:
            continue
        selected = {k: row.get(k) for k in ("company", "category") if row.get(k)}
        if row.folder:
            selected.update(folder_mode=True, folder=row.folder, folder_creation=row.folder_creation)
        if not selected:
            raise frappe.PermissionError
        result.append(selected)
    return result or [{}]


def matches(rule, company, category):
    return rule.get("company", company) == company and rule.get("category", category) == category


def pinned_id(message):
    """Only links in the employee's message can authorize non-current editions."""
    if message.is_forwarded:
        return None
    soup = BeautifulSoup(message.text or message.content or "", "html.parser")
    for quoted in soup.select("blockquote, pre, code"):
        quoted.decompose()
    links = [a["href"] for a in soup.select("a[href]")]
    links.extend(re.findall(r"(?<!\S)(?:https?://[^/\s]+)?/app/dinext-document-revision/[^\s<>]+",
                            soup.get_text(" ", strip=True)))
    revisions = set()
    for link in links:
        try:
            url = urlsplit(link)
            if url.scheme or url.netloc:
                home = urlsplit(get_url())
                if (url.scheme, url.netloc) != (home.scheme, home.netloc):
                    continue
        except ValueError:
            continue
        if url.path.startswith(REVISION_PATH):
            revision = unquote(url.path[len(REVISION_PATH):]).rstrip(".,;:!?)]")
            if revision and "/" not in revision and len(revision) <= 140:
                revisions.add(revision)
    if len(revisions) > 1:
        raise Clarify
    return next(iter(revisions), None)


def can_use():
    from dinext_dms import constants as c
    from dinext_dms.access import roles
    from dinext_dms.document_fields import can_read_ocr

    return bool(roles(frappe.session.user).intersection(c.ROLES) and can_read_ocr())


def _folder_id(name):
    from dinext_dms.folders import FolderTree

    visible = FolderTree().visible
    if name in visible:
        return name
    choices = [key for key, row in visible.items() if row.file_name.casefold() == name.casefold()]
    if len(choices) > 1:
        raise Clarify
    if not choices:
        raise frappe.PermissionError
    return choices[0]


def selection(route, folder, target_doctype, target_name):
    from dinext_dms import catalog, constants as c, semantic

    selected = {}
    if folder:
        selected.update(folder_mode=True, folder=_folder_id(folder))
    targets = []
    if bool(target_doctype) != bool(target_name):
        raise Clarify
    if target_doctype:
        targets.append({"doctype": target_doctype, "name": target_name, "exact": True})
    pinned = pinned_id(route.message)
    document = None
    for message in (route.message, *route.context_messages):
        if not message.link_doctype:
            continue
        if message.link_doctype == c.DOCUMENT:
            if document and message.link_document != document:
                raise Clarify
            document = message.link_document
        elif message.link_doctype == c.REVISION:
            if message is route.message and not message.is_forwarded:
                if pinned and message.link_document != pinned:
                    raise Clarify
                pinned = message.link_document
        else:
            targets.append({"doctype": message.link_doctype, "name": message.link_document, "exact": True})
    # DMS unions records of the same type. Never let a model-supplied
    # project broaden an explicit Raven project link.
    if len({r["doctype"] for r in targets}) != len({(r["doctype"], r["name"]) for r in targets}):
        raise Clarify
    selected["related_records"] = targets
    selected = semantic.parse_filters(selected)
    if not catalog.related_records_allowed(selected["related_records"], frappe.session.user):
        raise frappe.PermissionError
    if semantic.folder_scope(selected, remember=True) == set():
        raise frappe.PermissionError
    return selected, pinned, document


def areas(agent, selection):
    """A search below two folder roots is possible only inside their intersection."""
    from dinext_dms import semantic

    requested = semantic.folder_scope(selection)
    if requested == set():
        return
    for rule in rules(agent):
        allowed = semantic.folder_scope(rule)
        if allowed == set():
            continue
        if requested is not None and allowed is not None:
            if requested <= allowed:
                yield {**rule, **selection}
            elif allowed <= requested:
                yield {**selection, **rule}
        else:
            yield {**rule, **selection}


def in_area(source, area):
    from dinext_dms import catalog, constants as c, semantic

    physical = semantic.folder_scope(area)
    if physical == set() or not semantic.readable(source, physical):
        return False
    parent = frappe.get_doc(c.DOCUMENT, source["document"])
    if not matches(area, parent.get(c.COMPANY), parent.category):
        return False
    targets = area.get("related_records", [])
    if targets:
        if not catalog.related_records_allowed(targets, frappe.session.user):
            return False
        _, refs = catalog.related_constraints(targets)
        if refs is not None:
            linked = refs.get(parent.name, ())
            if None not in linked and source["revision"] not in linked:
                return False
    return True


def _words(text):
    return " ".join(re.findall(r"\w+", (text or "").casefold()))


def resolve_document(document, areas):
    """Prefer exact IDs, numbers and titles, then a unique whole phrase in a visible title."""
    from dinext_dms import catalog, semantic

    exact, titles = set(), set()
    value = document.strip().casefold()
    phrase = _words(value)
    if not phrase:
        raise Clarify
    for area in areas:
        selected = {k: v for k, v in area.items() if k not in ("folder", "folder_creation", "folder_mode")}
        physical = semantic.folder_scope(area)
        if physical == set():
            continue
        start = scan = 0
        while start is not None:
            page = catalog.list_documents(**selected, physical_folders=physical, start=start, scan_start=scan)
            for item in page["items"]:
                if any((item.get(key) or "").casefold() == value
                       for key in ("document", "document_number", "title")):
                    exact.add(item["name"])
                    if len(exact) > 1:
                        raise Clarify
                elif len(titles) < 2 and f" {phrase} " in f" {_words(item.get('title'))} ":
                    titles.add(item["name"])
            start, scan = page["next"], page.get("next_scan", 0)
    found = exact or titles
    if len(found) != 1:
        raise Clarify
    return found.pop()


def binding(revision, *, pinned):
    from dinext_dms import constants as c, semantic

    document = frappe.db.get_value(c.REVISION, revision, "document")
    source = document and semantic.binding(document, revision, effective=not pinned)
    if not source:
        raise frappe.PermissionError
    return source


def verify(check, agent_name):
    """Every supplied chunk, including uncited material, may have influenced the answer."""
    if "dinext_dms" not in frappe.get_installed_apps() or not can_use():
        return False
    from dinext_huf_raven.bots import bot_for_agent

    if not bot_for_agent(agent_name) or not assigned(frappe.get_doc("Agent", agent_name)):
        return False
    current = list(areas(agent_name, check["selection"]))
    return all(any(in_area(src, area) for area in current) for src in check["sources"])


def recheck(check, agent_name):
    if not check.get("sources"):
        return check.get("status") in {"error", "empty", "clarify"}
    try:
        return verify(check, agent_name)
    except (frappe.DoesNotExistError, frappe.PermissionError, frappe.ValidationError, ValueError, KeyError, TypeError):
        return False


def managed_file(doc):
    """Cover both DMS originals and ERP attachments registered as DMS sources."""
    if doc.get("custom_dinext_is_dms"):
        return True
    if "dinext_dms" not in frappe.get_installed_apps():
        return False
    from dinext_dms.attachment_sources import attached_document, registered_documents

    return bool(attached_document(doc) or next(registered_documents(doc), None))
