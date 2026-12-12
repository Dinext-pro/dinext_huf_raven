app_name = "dinext_huf_raven"
app_title = "Dinext Huf Raven"
app_publisher = "Dinext"
app_description = "Use Huf assistants in Raven with the employee's Frappe permissions."
app_email = "info@dinext.ru"
required_apps = ["raven", "huf"]

doc_events = {
    "Raven Message": {"after_insert": "dinext_huf_raven.bridge.on_message"},
    "Agent": {
        "on_update": "dinext_huf_raven.bots.on_agent_update",
        "on_trash": "dinext_huf_raven.bots.on_agent_trash",
        "before_rename": "dinext_huf_raven.bots.before_agent_rename",
        "after_rename": "dinext_huf_raven.bots.after_agent_rename",
    },
    "Dinext AI Settings": {"on_update": "dinext_huf_raven.bots.on_settings_update"},
    "Document Management Settings": {
        "onload": "dinext_huf_raven.dms_settings.onload",
        "validate": "dinext_huf_raven.dms_settings.validate",
    },
}
scheduler_events = {
    "cron": {
        "* * * * *": ["dinext_huf_raven.bridge.recover", "dinext_huf_raven.bots.reconcile"],
    }
}
override_whitelisted_methods = {
    "raven.api.raven_users.get_list": "dinext_huf_raven.catalog.get_raven_users",
    "raven.api.raven_channel.create_direct_message_channel": "dinext_huf_raven.catalog.create_direct_message_channel",
    "raven.api.threads.get_all_threads": "dinext_huf_raven.threads.get_all_threads",
    "raven.api.threads.get_unread_threads": "dinext_huf_raven.threads.get_unread_threads",
}
permission_query_conditions = {"Raven User": "dinext_huf_raven.catalog.raven_user_condition"}
has_permission = {"Raven User": "dinext_huf_raven.catalog.raven_user_permission"}
huf_tools = "dinext_huf_raven.registry.TOOLS"

raven_message_card = "dinext_huf_raven.cards.get_message_card"
raven_message_decision = "dinext_huf_raven.actions.decide"
raven_dictation_settings = "dinext_huf_raven.dictation.settings"
raven_transcribe_draft = "dinext_huf_raven.dictation.transcribe"
final_has_permission = {"File": ["dinext_huf_raven.cards.file_permission"]}
after_request = ["dinext_huf_raven.cards.private_headers"]

doctype_js = {"Document Management Settings": "public/js/document_management_settings.js"}

after_migrate = ["dinext_huf_raven.dms_settings.configure", "dinext_huf_raven.bots.reconcile"]
after_install = ["dinext_huf_raven.bots.reconcile"]
after_app_install = ["dinext_huf_raven.dms_settings.on_app_install"]
after_app_uninstall = ["dinext_huf_raven.dms_settings.on_app_uninstall"]


raven_start_voice_transcription = "dinext_huf_raven.voice.start"
raven_get_voice_transcription = "dinext_huf_raven.voice.status"
raven_get_agent_chat = "dinext_huf_raven.chat.window"
raven_act_on_agent_chat = "dinext_huf_raven.chat.action"

doc_events["Raven Message"]["on_trash"] = "dinext_huf_raven.voice.on_message_trash"
scheduler_events["cron"].setdefault("* * * * *", []).append("dinext_huf_raven.voice.recover")



huf_conversation_access = "dinext_huf_raven.provenance.check_huf_conversation"
_protected_huf_doctypes = (
    "Agent Conversation", "Agent Message", "Agent Run", "Agent Tool Call", "Agent Context Artifact", "Artifact",
)
final_has_permission.update({
    doctype: ["dinext_huf_raven.provenance.record_permission"] for doctype in _protected_huf_doctypes
})
final_has_permission.setdefault("File", []).append("dinext_huf_raven.provenance.file_permission")
final_permission_query_conditions = {
    **globals().get("final_permission_query_conditions", {}),
    **{doctype: "dinext_huf_raven.provenance.query_condition" for doctype in (*_protected_huf_doctypes, "File")},
}

doc_events["Raven Message"].update({
    "validate": "dinext_huf_raven.voice_provenance.sanitize_marker",
    "on_update": "dinext_huf_raven.voice.on_message_update",
})
doc_events.setdefault("File", {}).update({
    "on_update": "dinext_huf_raven.voice.on_file_change",
    "on_trash": "dinext_huf_raven.voice.on_file_change",
})
