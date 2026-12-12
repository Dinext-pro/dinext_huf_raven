async function refresh_transcription_author(frm) {
    const request = {};
    frm.transcription_author_request = request;
    frm.toggle_display("transcription_author", false);
    if (!frm.doc.enabled || !frm.doc.enable_dictation || !frm.doc.dictation_agent) {
        return;
    }
    const options = await frappe.xcall(
        "dinext_huf_raven.dinext_huf_raven.doctype.dinext_ai_settings.dinext_ai_settings.transcription_options",
        {agent: frm.doc.dictation_agent}
    );
    if (frm.transcription_author_request !== request) {
        return;
    }
    frm.transcription_authors = options.authors || [];
    frm.toggle_display("transcription_author", options.show_author);
}

frappe.ui.form.on("Dinext AI Settings", {
    setup(frm) {
        frm.set_query("dictation_agent", () => ({
            filters: {disabled: 0, stt_model: ["is", "set"]},
        }));
        frm.set_query("transcription_author", () => ({
            filters: {name: ["in", frm.transcription_authors || []]},
        }));
    },
    refresh: refresh_transcription_author,
    enabled: refresh_transcription_author,
    enable_dictation: refresh_transcription_author,
    dictation_agent: refresh_transcription_author,
});
