import frappe
from frappe import _
from frappe.model.document import Document

from dinext_huf_raven import bots


class DinextAISettings(Document):
    def validate(self):
        if (self.get("transcription_author") and self.has_value_changed("transcription_author")
                and not bots.active_pair({"raven_bot": self.transcription_author})):
            frappe.throw(_("Select an active Raven bot linked to a Huf agent."))


@frappe.whitelist()
def transcription_options(agent):
    frappe.get_single("Dinext AI Settings").check_permission("read")
    if bots.active_pair({"agent": agent}):
        return {"show_author": False}
    return {"show_author": True, "authors": bots.active_bot_names()}
