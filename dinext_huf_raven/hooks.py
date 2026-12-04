app_name = "dinext_huf_raven"
app_title = "Dinext Huf Raven"
app_publisher = "Dinext"
app_description = "Use Huf assistants in Raven with the employee's Frappe permissions."
app_email = "info@dinext.ru"
required_apps = ["raven", "huf"]

doc_events = {"Raven Message": {"after_insert": "dinext_huf_raven.bridge.on_message"}}
scheduler_events = {"cron": {"*/5 * * * *": ["dinext_huf_raven.bridge.recover"]}}
huf_tools = "dinext_huf_raven.registry.TOOLS"

raven_message_card = "dinext_huf_raven.cards.get_message_card"
raven_message_decision = "dinext_huf_raven.actions.decide"
raven_dictation_settings = "dinext_huf_raven.dictation.settings"
raven_transcribe_draft = "dinext_huf_raven.dictation.transcribe"
final_has_permission = {"File": ["dinext_huf_raven.cards.file_permission"]}
after_request = ["dinext_huf_raven.cards.private_headers"]

after_migrate = ["dinext_huf_raven.setup.migrate_delivery_instructions"]
