frappe.ui.form.on("Document Management Settings", {
    setup(frm) {
        if (frm.fields_dict.custom_dinext_raven_dms_scopes) {
            frm.set_query("folder", "custom_dinext_raven_dms_scopes", () => ({
                query: "dinext_dms.folders.get_folder_options",
            }));
        }
    },
    refresh(frm) {
        if (frm.fields_dict.custom_dinext_raven_dms_scopes) {
            frm.toggle_display(
                ["custom_dinext_raven_dms_search", "custom_dinext_raven_dms_scopes"],
                Boolean(frm.doc.__onload?.dms_category)
            );
        }
    },
});

frappe.ui.form.on("Dinext AI Document Scope", {
    custom_dinext_raven_dms_scopes_add(frm, cdt, cdn) {
        frappe.model.set_value(cdt, cdn, "category_type", frm.doc.__onload.dms_category);
    },
});
