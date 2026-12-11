import frappe
from frappe import _
from frappe.model.document import Document


class DinextAISettings(Document):
    def onload(self):
        if "dinext_dms" in frappe.get_installed_apps():
            from dinext_dms.constants import CATEGORY

            self.set_onload("dms_category", CATEGORY)

    def validate(self):
        if not self.get("dms_scopes"):
            return
        if "dinext_dms" not in frappe.get_installed_apps():
            frappe.throw(_("Document management is unavailable."))
        from dinext_dms import constants, semantic

        before = self.get_doc_before_save()
        existing = {row.name: row for row in before.get("dms_scopes", [])} if before else {}
        for row in self.dms_scopes:
            row.category_type = constants.CATEGORY
            if not (row.company or row.category or row.folder):
                frappe.throw(_("Select a company, document category or folder."))
            row.folder_creation = None
            if row.folder:
                filters = {"folder_mode": True, "folder": row.folder}
                prior = existing.get(row.name)
                if prior and prior.folder == row.folder and prior.folder_creation:
                    filters["folder_creation"] = prior.folder_creation
                if semantic.folder_scope(filters, remember=True) == set():
                    frappe.throw(_("The selected document folder is unavailable."))
                row.folder_creation = filters["folder_creation"]
