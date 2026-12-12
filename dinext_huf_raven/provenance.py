"""Keep Raven conversation data behind verified Raven access."""

from contextlib import contextmanager
from contextvars import ContextVar

import frappe
from pypika.functions import Lower
from pypika.terms import LiteralValue

from dinext_huf_raven import bridge
from dinext_huf_raven.raven_context import EVENT, denied


CONVERSATION = "Agent Conversation"
FORK = "Dinext Chat Fork"
# A fork row marks its child. Its source may be an ordinary Huf conversation.
_MARKERS = ((EVENT, "huf_conversation"), (FORK, "conversation"))
_REFERENCES = {
    "Agent Message": (("agent_run", "Agent Run"),),
    "Agent Run": (),
    "Agent Tool Call": (("agent_run", "Agent Run"),),
    "Agent Context Artifact": (("agent_run", "Agent Run"),),
    "Artifact": (("message", "Agent Message"),),
}
_FILE_PARENTS = (CONVERSATION, *_REFERENCES)
_MAX_FORK_DEPTH = 15
_CONTEXT = ContextVar("dinext_raven_conversation_access", default=frozenset())
_CREATION = ContextVar("dinext_raven_conversation_creation", default=None)


def _is_raven_channel(value):
    return isinstance(value, str) and value.lower() == bridge.PRIVATE_CHANNEL


def protected_conversation(name):
    """Identify persisted Raven work, even if Huf stored a different channel label."""
    if not isinstance(name, str) or not name:
        return False
    if _is_raven_channel(frappe.db.get_value(CONVERSATION, name, "channel")):
        return True
    return any(
        frappe.db.table_exists(doctype) and frappe.db.exists(doctype, {field: name})
        for doctype, field in _MARKERS
    )


def _current_user(user=None):
    current = frappe.session.user
    return current if current and current != "Guest" and user in (None, current) else None


def _site():
    return getattr(frappe.local, "site", None)


@contextmanager
def allow_conversation(name, user):
    """Grant a single conversation to server code that already verified Raven access."""
    if not isinstance(name, str) or not name or not user or _current_user(user) != user:
        denied()
    token = _CONTEXT.set(_CONTEXT.get() | {(_site(), user, name)})
    try:
        yield
    finally:
        _CONTEXT.reset(token)


@contextmanager
def allow_conversation_creation(user):
    """Allow Frappe to evaluate a new conversation for the authorized Raven employee."""
    if not user or _current_user(user) != user:
        denied()
    token = _CREATION.set((_site(), user))
    try:
        yield
    finally:
        _CREATION.reset(token)


def _allowed_names(user):
    if not _current_user(user):
        return set()
    site = _site()
    names = {name for context_site, actor, name in _CONTEXT.get() if context_site == site and actor == user}
    event_name = frappe.flags.get("dinext_ai_event")
    if event_name:
        event = frappe.db.get_value(
            EVENT, event_name, ["requester_user", "huf_conversation", "status"], as_dict=True,
        )
        if (event and event.requester_user == user and event.huf_conversation
                and event.status in {"Running", "Ready", "Delivered"}):
            names.add(event.huf_conversation)
    return names


def _fork_parent(conversation):
    if frappe.db.table_exists(FORK):
        return frappe.db.get_value(FORK, {"conversation": conversation}, "parent_conversation")
    return None


def _check_approved_tool(conversation, user):
    # Queued approvals run outside the Raven HTTP request. Reconstruct their
    # original authority, including inputs inherited when a conversation was forked.
    visited = set()
    found_source = False
    agent = None
    while conversation:
        if conversation in visited or len(visited) >= _MAX_FORK_DEPTH:
            denied()
        visited.add(conversation)
        doc = frappe.get_doc(CONVERSATION, conversation)
        if (doc.owner != user or not doc.agent or doc.status in {"Trashed", "Deleted"}
                or doc.get("execution_host") == "desktop"):
            denied()
        if agent is None:
            agent = doc.agent
        if doc.agent != agent:
            denied()
        events = frappe.get_all(
            EVENT, filters={"huf_conversation": conversation}, pluck="name", limit=bridge.MAX_HISTORY_EVENTS + 1,
        )
        if len(events) > bridge.MAX_HISTORY_EVENTS:
            denied()
        for event_name in events:
            event = frappe.get_doc(EVENT, event_name)
            if event.requester_user != user or event.agent != agent:
                denied()
            bridge.authorize_event(event)
            bridge._check_reads(event)
            found_source = True
        conversation = _fork_parent(conversation)
    if not found_source:
        denied()


def check_huf_conversation(conversation_id, user=None, operation=None):
    """Huf hook. Native conversations retain their own access rules."""
    if not protected_conversation(conversation_id):
        return None
    actor = _current_user(user)
    if not actor:
        denied()
    if operation == "approved_tool":
        try:
            _check_approved_tool(conversation_id, actor)
        except frappe.DoesNotExistError:
            denied()
        return True
    if conversation_id in _allowed_names(actor):
        return True
    denied()


def _record_conversations(doc):
    if doc.doctype == CONVERSATION:
        if doc.name:
            yield doc.name
        return
    if doc.get("conversation"):
        yield doc.conversation
    for field, target in _REFERENCES.get(doc.doctype, ()):
        name = doc.get(field)
        if name:
            try:
                related = frappe.get_doc(target, name)
            except frappe.DoesNotExistError:
                continue
            yield from _record_conversations(related)


def record_permission(doc, ptype=None, user=None, **kwargs):
    """Frappe's final veto for Huf conversations and their records."""
    if not doc:
        return None
    user = _current_user(user)
    allowed = _allowed_names(user) if user else set()
    if doc.doctype == CONVERSATION and _is_raven_channel(doc.get("channel")) and doc.name not in allowed:
        if (ptype == "create" and doc.get("__islocal") and doc.owner == user
                and _CREATION.get() == (_site(), user)):
            return None
        return False
    for name in set(_record_conversations(doc)) - allowed:
        if protected_conversation(name):
            return False
    return None


def file_permission(doc, ptype=None, user=None, **kwargs):
    if not doc or doc.attached_to_doctype not in _FILE_PARENTS or not doc.attached_to_name:
        return None
    try:
        parent = frappe.get_doc(doc.attached_to_doctype, doc.attached_to_name)
    except frappe.DoesNotExistError:
        return None
    return record_permission(parent, ptype=ptype, user=user)


def _protected_names_query(user):
    conversation = frappe.qb.DocType(CONVERSATION).as_("dinext_protected_conversation")
    condition = Lower(conversation.channel) == bridge.PRIVATE_CHANNEL
    for doctype, field in _MARKERS:
        if frappe.db.table_exists(doctype):
            marker = frappe.qb.DocType(doctype)
            condition |= conversation.name.isin(frappe.qb.from_(marker).select(marker[field]))
    actor = _current_user(user)
    allowed = _allowed_names(actor) if actor else set()
    if allowed:
        condition &= conversation.name.notin([LiteralValue(frappe.db.escape(name)) for name in sorted(allowed)])
    return frappe.qb.from_(conversation).select(conversation.name).where(condition)


def _record_names_query(doctype, protected, queries):
    if doctype in queries:
        return queries[doctype]
    table = frappe.qb.DocType(doctype).as_("dinext_" + doctype.lower().replace(" ", "_"))
    condition = table.conversation.isin(protected)
    for field, target in _REFERENCES[doctype]:
        condition |= table[field].isin(_record_names_query(target, protected, queries))
    query = frappe.qb.from_(table).select(table.name).where(condition)
    queries[doctype] = query
    return query


def query_condition(user=None, doctype=None):
    """Omit protected rows from native lists, including rows shared by DocShare."""
    if doctype not in (*_FILE_PARENTS, "File"):
        return None
    queries = {CONVERSATION: _protected_names_query(user)}
    protected = queries[CONVERSATION]
    if doctype == "File":
        file = frappe.qb.DocType("File").as_("dinext_protected_file")
        condition = None
        for parent in _FILE_PARENTS:
            target = _record_names_query(parent, protected, queries)
            linked = (file.attached_to_doctype == parent) & file.attached_to_name.isin(target)
            condition = linked if condition is None else condition | linked
        hidden = frappe.qb.from_(file).select(file.name).where(condition)
    else:
        hidden = _record_names_query(doctype, protected, queries)
    return f"`tab{doctype}`.`name` not in ({hidden.get_sql()})"
