frappe.ui.form.on("Dinext AI Settings", {
    setup(frm) {
        frm.set_query("folder", "dms_scopes", () => ({
            query: "dinext_dms.folders.get_folder_options",
        }));
    },
    refresh(frm) {
        frm.toggle_display(["dms_section", "dms_scopes"], Boolean(frm.doc.__onload?.dms_category));
    },
});

frappe.ui.form.on("Dinext AI Document Scope", {
    dms_scopes_add(frm, cdt, cdn) {
        frappe.model.set_value(cdt, cdn, "category_type", frm.doc.__onload.dms_category);
    },
});
