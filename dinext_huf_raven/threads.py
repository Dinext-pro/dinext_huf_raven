"""Project real, readable Raven threads into AI Agents without changing their handler."""

from collections import defaultdict

import frappe
from frappe.query_builder import Order
from frappe.query_builder.functions import Coalesce, Count
from frappe.utils import cint

from dinext_huf_raven import bots
from dinext_huf_raven.raven_context import EVENT, mentioned_assistants


def _search(content):
    words = (content or "").split()
    mine = any(word.casefold() == "is:mine" for word in words)
    return mine, " ".join(word for word in words if word.casefold() != "is:mine") if mine else content


def _enabled(value):
    return str(value).lower() in {"1", "true"}


def _accessible_bots():
    return {
        link.raven_bot: (link.raven_user, link.agent)
        for link, allowed in bots.catalog_bindings(frappe.session.user) if allowed
    }


def _candidates(workspace, channel_id, query_text, users, unread):
    """Page by actual thread, never by event. Scope even the candidate IDs to Raven readers."""
    user = frappe.session.user
    thread = frappe.qb.DocType("Raven Channel")
    parent = frappe.qb.DocType("Raven Channel").as_("parent_room")
    root = frappe.qb.DocType("Raven Message")
    member = frappe.qb.DocType("Raven Channel Member")
    space = frappe.qb.DocType("Raven Workspace Member")
    joined = frappe.qb.from_(member).select(member.channel_id).where(member.user_id == user)
    workspaces = frappe.qb.from_(space).select(space.workspace).where(space.user == user)
    eligible = (thread.is_ai_thread == 1) & thread.name.isin(joined)
    if users:
        managed = frappe.qb.from_(member).select(member.channel_id).where(member.user_id.isin(users))
        eligible |= (thread.is_ai_thread == 0) & thread.name.isin(managed) & parent.name.isin(managed)
    visible = ((parent.is_direct_message == 1) & parent.name.isin(joined)) | (
        (parent.is_direct_message == 0) & parent.workspace.isin(workspaces)
        & ((parent.type.isin(["Open", "Public"])) | parent.name.isin(joined))
    )
    query = (
        frappe.qb.from_(thread)
        .join(root).on((root.name == thread.name) & (root.is_thread == 1))
        .join(parent).on(parent.name == root.channel_id)
        .select(thread.name, thread.workspace, thread.last_message_timestamp, thread.is_ai_thread,
                thread.is_dm_thread, root.name.as_("thread_message_id"), root.channel_id,
                root.message_type, root.text, root.content, root.file, root.poll_id, root.is_bot_message,
                root.bot, root.hide_link_preview, root.link_doctype, root.link_document,
                root.image_height, root.image_width, root.owner, root.creation)
        .where((thread.is_thread == 1) & (thread.is_archived == 0) & (parent.is_archived == 0))
        .where(eligible & visible)
        .orderby(Coalesce(thread.last_message_timestamp, root.creation), thread.name, order=Order.desc)
    )
    if workspace:
        query = query.where((thread.workspace == workspace) | (thread.is_dm_thread == 1))
    if channel_id and channel_id != "all":
        query = query.where(root.channel_id == channel_id)
    if query_text:
        query = query.where(root.content.like(f"%{query_text}%"))
    if unread is not None:
        query = query.where(thread.name.isin(unread))
    return query


def _evidence(rows, mappings):
    """Collect agent identities and requesters, never private answers or Huf history."""
    matches = defaultdict(set)
    if not mappings:
        return matches
    ids = [row.name for row in rows if not row.is_ai_thread]
    if not ids:
        return matches
    roots = {row.name: row.channel_id for row in rows}
    turns = frappe.get_all(
        EVENT, filters={"raven_bot": ["in", list(mappings)], "status": ["!=", "Denied"]},
        or_filters={key: ["in", ids] for key in ("channel_id", "source_message", "reply_message")},
        fields=["channel_id", "root_channel", "source_message", "reply_message",
                "raven_bot", "agent", "requester_user"],
    )
    for event in turns:
        profile, agent = mappings[event.raven_bot]
        if agent != event.agent:
            continue
        if roots.get(event.channel_id) == event.root_channel:
            matches[event.channel_id].add((profile, event.requester_user))
        for anchor in (event.source_message, event.reply_message):
            if anchor and roots.get(anchor) == event.channel_id == event.root_channel:
                matches[anchor].add((profile, event.requester_user))
    return matches


def _visible_page(rows, mappings, mine):
    evidence = _evidence(rows, mappings)
    user = frappe.session.user
    ids = [row.name for row in rows]
    profiles = {profile for profile, _ in mappings.values()}
    rooms = defaultdict(set)
    if profiles:
        for member in frappe.get_all(
            "Raven Channel Member",
            filters={"channel_id": ["in", ids + [row.channel_id for row in rows]], "user_id": ["in", list(profiles)]},
            fields=["channel_id", "user_id"],
        ):
            rooms[member.channel_id].add(member.user_id)
    for row in rows:
        if not frappe.has_permission("Raven Message", "read", doc=row.name):
            continue
        if row.is_ai_thread:
            if not mine or row.owner == user:
                yield row
            continue
        valid = rooms[row.name] & rooms[row.channel_id]
        if not valid:
            continue
        turns = evidence[row.name]
        if not row.is_bot_message and "userMention" in (row.text or ""):
            mentions = mentioned_assistants(frappe.get_doc("Raven Message", row.name))
            if len(mentions) == 1:
                turns.add((next(iter(mentions)), row.owner))
        if any(profile in valid and (not mine or requester == user) for profile, requester in turns):
            yield row


def _decorate(rows, fetch_members):
    from raven.api.raven_message import attach_voice_payloads
    from raven.utils import get_channel_members, get_thread_reply_count

    for row in rows:
        row.reply_count = get_thread_reply_count(row.name)
        if _enabled(fetch_members) and not row.is_ai_thread and not row.is_dm_thread:
            row.participants = [{"user_id": key} for key in get_channel_members(row.name)]
    return attach_voice_payloads(rows, id_field="thread_message_id")


@frappe.whitelist(methods=["GET"])
def get_all_threads(workspace: str = None, content: str = None, channel_id: str = None,
                    is_ai_thread: int = 0, start_after: int = 0, limit: int = 10,
                    only_show_unread: bool = False, fetch_members: bool = True):
    from raven.api.threads import get_all_threads as original

    if not _enabled(is_ai_thread):
        return original(workspace, content, channel_id, is_ai_thread, start_after, limit, only_show_unread, fetch_members)
    frappe.flags.dinext_private_response = True
    mine, query_text = _search(content)
    unread = None
    if _enabled(only_show_unread):
        unread = [row.name for row in get_unread_threads(workspace)]
        if not unread:
            return []
    mappings = _accessible_bots()
    query = _candidates(workspace, channel_id, query_text, [v[0] for v in mappings.values()], unread)
    offset, count = max(cint(start_after), 0), min(max(cint(limit), 1), 100)
    results, cursor = [], 0
    while True:
        batch = query.limit(50).offset(cursor).run(as_dict=True)
        if not batch:
            break
        for row in _visible_page(batch, mappings, mine):
            if offset:
                offset -= 1
                continue
            results.append(row)
            if len(results) == count:
                return _decorate(results, fetch_members)
        if len(batch) < 50:
            break
        cursor += len(batch)
    return _decorate(results, fetch_members)


@frappe.whitelist(methods=["GET"])
def get_unread_threads(workspace: str = None, thread_id: str = None):
    """Keep Raven's batch watermark. A bot can send under the requester's database owner."""
    from raven.api.threads import get_unread_threads as original

    frappe.flags.dinext_private_response = True
    result = {row.name: row for row in original(workspace, thread_id)}
    thread = frappe.qb.DocType("Raven Channel")
    member = frappe.qb.DocType("Raven Channel Member")
    message = frappe.qb.DocType("Raven Message")
    user = frappe.session.user
    event = frappe.qb.DocType(EVENT)
    replies = frappe.qb.from_(event).select(event.reply_message).where(event.reply_message.isnotnull())
    query = (
        frappe.qb.from_(thread)
        .join(member).on((thread.name == member.channel_id) & (member.user_id == user))
        .join(message).on(message.channel_id == thread.name)
        .select(thread.name, thread.workspace, Count(Coalesce(message.message_batch_id, message.name))
                .distinct().as_("unread_count"))
        .where((thread.is_thread == 1) & (thread.is_archived == 0) & (message.message_type != "System"))
        .where(message.creation > Coalesce(member.last_visit, "2000-11-11"))
        .where(((thread.is_ai_thread == 1) & ((message.owner != user) | (message.is_bot_message == 1)))
               | ((thread.is_ai_thread == 0) & (message.is_bot_message == 1)
                  & (message.owner == user) & message.name.isin(replies)))
        .groupby(thread.name)
    )
    if workspace:
        query = query.where((thread.workspace == workspace) | (thread.is_dm_thread == 1))
    if thread_id:
        query = query.where(thread.name == thread_id)
    for row in query.run(as_dict=True):
        if not frappe.has_permission("Raven Message", "read", doc=row.name):
            continue
        if row.name in result:
            result[row.name].unread_count += row.unread_count
        else:
            result[row.name] = row
    return list(result.values())
