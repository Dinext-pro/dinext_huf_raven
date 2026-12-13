"""Integrate Raven search scopes into the standard DMS settings form."""

import frappe
from frappe import _

SETTINGS = "Document Management Settings"
ROW = "Dinext AI Document Scope"
SECTION = "custom_dinext_raven_dms_search"
SCOPES = "custom_dinext_raven_dms_scopes"
MODULE = "Dinext Huf Raven"
APPS = {"dinext_huf_raven", "dinext_dms"}


def available():
    return APPS.issubset(frappe.get_installed_apps()) and frappe.db.exists("DocType", SETTINGS)


def configure():
    if not available():
        return
    from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

    fields = [df.fieldname for df in frappe.get_meta(SETTINGS).fields if df.fieldname not in (SECTION, SCOPES)]
    anchor = frappe.db.get_value("Custom Field", {"dt": SETTINGS, "fieldname": SECTION}, "insert_after")
    create_custom_fields({SETTINGS: [
        {"fieldname": SECTION, "label": "DMS Document Search", "fieldtype": "Section Break",
         "insert_after": anchor if anchor in fields else fields[-1], "collapsible": 1, "module": MODULE},
        {"fieldname": SCOPES, "label": "Document Search Restrictions", "fieldtype": "Table",
         "insert_after": SECTION, "options": ROW, "module": MODULE,
         "description": "Assign dinext_search_dms in Huf. Without rows the agent can search all documents the "
                        "employee can read. A document must match all fields in at least one row for that agent."},
    ]})


def on_app_install(app):
    if app in APPS or app == "document_management":
        configure()


def on_app_uninstall(app):
    if app != "dinext_dms" or app in frappe.get_installed_apps():
        return
    for name in frappe.get_all("Custom Field", filters={
        "dt": SETTINGS, "module": MODULE, "fieldname": ["in", [SCOPES, SECTION]],
    }, pluck="name", order_by="idx desc"):
        frappe.delete_doc("Custom Field", name, ignore_permissions=True)


def onload(doc, method=None):
    if available():
        from dinext_dms.constants import CATEGORY

        doc.set_onload("dms_category", CATEGORY)


def validate(doc, method=None):
    rows = doc.get(SCOPES) or []
    if not rows:
        return
    if not available():
        frappe.throw(_("Document management is unavailable."))
    from dinext_dms import constants, semantic

    before = doc.get_doc_before_save()
    existing = {row.name: row for row in before.get(SCOPES, [])} if before else {}
    for row in rows:
        row.category_type = constants.CATEGORY
        if not (row.company or row.category or row.folder):
            frappe.throw(_("Select a company, document category or folder."))
        if row.category and not frappe.db.exists(constants.CATEGORY, row.category):
            frappe.throw(_("The selected document category is unavailable."))
        row.folder_creation = None
        if row.folder:
            filters = {"folder_mode": True, "folder": row.folder}
            prior = existing.get(row.name)
            if prior and prior.folder == row.folder and prior.folder_creation:
                filters["folder_creation"] = prior.folder_creation
            if semantic.folder_scope(filters, remember=True) == set():
                frappe.throw(_("The selected document folder is unavailable."))
            row.folder_creation = filters["folder_creation"]


def rows_for(agent):
    if not available() or not frappe.get_meta(SETTINGS).has_field(SCOPES):
        raise frappe.PermissionError
    return frappe.get_all(ROW, filters={
        "parent": SETTINGS, "parenttype": SETTINGS, "parentfield": SCOPES, "agent": agent,
    }, fields=["agent", "company", "category", "folder", "folder_creation"])
