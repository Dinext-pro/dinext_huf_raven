import frappe

from dinext_huf_raven.bots import adopt_legacy_pair


def execute():
    settings = frappe.get_single("Dinext AI Settings")
    if settings.agent and settings.raven_bot:
        adopt_legacy_pair(settings.agent, settings.raven_bot)
