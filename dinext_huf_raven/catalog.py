"""Keep both Raven directory endpoints and DM creation scoped to the requester."""

import frappe

from dinext_huf_raven import bots
from dinext_huf_raven.raven_context import denied


@frappe.whitelist()
def get_raven_users():
    from raven.api.raven_users import get_list

    users = get_list()
    hidden = bots.unavailable_users(frappe.session.user)
    frappe.flags.dinext_private_response = True
    return [user for user in users if user.name not in hidden]


def raven_user_condition(user=None):
    hidden = bots.unavailable_users(user or frappe.session.user)
    if hidden:
        names = ", ".join(frappe.db.escape(name) for name in sorted(hidden))
        return f"`tabRaven User`.`name` not in ({names})"
    return None


def raven_user_permission(doc, ptype=None, user=None, **kwargs):
    if ptype not in (None, "read", "select") or doc.type != "Bot":
        return None
    if bots.is_unavailable(doc.name, user or frappe.session.user):
        return False
    return None


@frappe.whitelist(methods=["POST"])
def create_direct_message_channel(user_id: str):
    from raven.api.raven_channel import create_direct_message_channel as create_channel

    if bots.is_unavailable(user_id, frappe.session.user):
        denied()
    return create_channel(user_id)
