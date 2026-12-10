"""Queue recognition for a native Raven voice file, then publish one linked reply."""

import hashlib
from html import escape

import frappe
from frappe.utils import add_days, cint, now_datetime
from frappe.utils.background_jobs import is_job_enqueued

from dinext_huf_raven import bridge, dictation
from dinext_huf_raven.raven_context import denied
from dinext_huf_raven.voice_access import target as _target

from dinext_huf_raven.voice_provenance import JOB, allow_marker, fingerprint
PENDING = "Pending"
DONE = "Done"
FAILED = "Failed"
QUEUE_TIMEOUT = 300
IDLE = {"status": "idle"}


def _job_key(message_id, file_id, channel_id, user):
    parts = ("message", message_id) if message_id else ("draft", user, channel_id, file_id)
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()


def _speech_agent():
    return dictation._agent(frappe.get_single("Dinext AI Settings"))


def _publish_bot(agent):
    from dinext_huf_raven.bots import bot_for_agent

    config = frappe.get_single("Dinext AI Settings")
    bot = bot_for_agent(config.agent or agent.name)
    if not bot:
        denied()
    return bot


def _enqueue(name):
    frappe.enqueue(
        "dinext_huf_raven.voice.run", name=name, queue="long", timeout=QUEUE_TIMEOUT,
        job_id=f"dinext-voice-{name}", deduplicate=True, enqueue_after_commit=True,
    )


def _get(name, *, lock=False):
    if frappe.db.get_value(JOB, name, "name", for_update=lock):
        return frappe.get_doc(JOB, name, for_update=lock)
    return None


def _update(name, **fields):
    frappe.db.set_value(JOB, name, fields)


def _reply(job):
    if not job.reply_message:
        return None
    return frappe.db.get_value("Raven Message", {
        "name": job.reply_message, "channel_id": job.channel_id, "linked_message": job.message_id,
        "is_reply": 1, "is_bot_message": 1, "message_type": "Text",
    }, "name")


def _matches_source(job, file_doc):
    return job.file_id == file_doc.name and (not job.source_fingerprint or job.source_fingerprint == fingerprint(file_doc))


def _serialize(job, user, *, include_message=False, file_doc=None):
    if not job or (file_doc and not _matches_source(job, file_doc)):
        return IDLE.copy()
    result = {"status": job.status.lower(), "job_id": job.name}
    if job.status != DONE:
        return result
    if not job.message_id:
        if job.requester != user:
            denied()
        result["text"] = job.transcript or ""
        return result
    reply = _reply(job)
    if not reply:
        return IDLE.copy()
    result["reply_message"] = reply
    if include_message:
        from raven.api.raven_message import get_message_batch

        rows = get_message_batch(reply)
        result["message"] = rows[0] if rows else None
    return result


def _activate(name, values):
    prior = _get(name, lock=True)
    if prior is None:
        frappe.db.savepoint("dinext_voice_insert")
        try:
            return frappe.get_doc({"doctype": JOB, **values}).insert(ignore_permissions=True, set_name=name)
        except frappe.DuplicateEntryError:
            frappe.db.rollback(save_point="dinext_voice_insert")
            prior = _get(name, lock=True)
            if prior is None:
                raise
    if prior.source_fingerprint in (None, "", values["source_fingerprint"]):
        if prior.status == PENDING or (prior.status == DONE and (not prior.message_id or _reply(prior))):
            return prior
    else:
        _delete_reply(prior)
    _update(name, **values)
    prior.update(values)
    return prior


def start(channel_id, message_id=None, file_id=None):
    """Start once per published message, or once per user's current draft file."""
    if not channel_id or bool(message_id) == bool(file_id):
        denied()
    user = dictation._employee()
    message, file_doc = _target(channel_id, user, message_id, file_id, write=True)
    agent = _speech_agent()
    if message:
        _publish_bot(agent)
    name = _job_key(message_id, file_id, channel_id, user)
    job = _activate(name, {
        "channel_id": channel_id, "message_id": message_id, "file_id": file_doc.name,
        "requester": user, "agent": agent.name, "model": agent.stt_model,
        "language": None if message else getattr(frappe.local, "lang", None),
        "status": PENDING, "reply_message": None, "transcript": None,
        "source_fingerprint": fingerprint(file_doc), "recovery_attempts": 0,
    })
    if job.status == PENDING:
        _enqueue(job.name)
    frappe.flags.dinext_private_response = True
    return _serialize(job, user)


def status(job_id=None, message_id=None):
    """Return the caller's private draft text or an ordinary authorized Raven reply."""
    if bool(job_id) == bool(message_id):
        denied()
    user = dictation._employee()
    file_doc = None
    if message_id:
        message, file_doc = _target(None, user, message_id)
        key = _job_key(message.name, None, message.channel_id, user)
        job = _get(key)
    else:
        job = _get(job_id)
        if job and not job.message_id and job.requester != user:
            denied()
        if job:
            _, file_doc = _target(job.channel_id, user, job.message_id, job.file_id)
    frappe.flags.dinext_private_response = True
    return _serialize(job, user, include_message=True, file_doc=file_doc)


def _recognize(agent, file_doc, language):
    from huf.ai.voice.note_transcription import transcribe_voice_recording

    result = transcribe_voice_recording(agent.name, file_doc.get_content(), file_doc.file_name, language)
    return (result.get("text") or "").strip()


def _speech_for_event(event):
    config = frappe.get_single("Dinext AI Settings")
    agent = frappe.get_doc("Agent", event.agent)
    if agent.stt_model:
        config = frappe._dict(
            enabled=config.enabled, enable_dictation=config.enable_dictation,
            dictation_agent=agent.name, agent=agent.name,
        )
    return dictation._agent(config)


def transcribe_event(event, source_file=None):
    """Recognize an addressed note while retaining the event employee's permissions."""
    user = dictation._employee()
    if user != event.requester_user:
        denied()
    _message, file_doc = _target(event.channel_id, user, event.source_message)
    if source_file and source_file.get("file_id") != file_doc.name:
        denied()
    agent = _speech_for_event(event)
    text = _recognize(agent, file_doc, None)
    _message, current_file = _target(event.channel_id, user, event.source_message)
    if current_file.name != file_doc.name:
        denied()
    return text


def _publish(message, bot, text):
    # The worker is executing as the initiating employee, using Raven create permission.
    document = frappe.get_doc({
        "doctype": "Raven Message", "channel_id": message.channel_id,
        "message_type": "Text", "text": "<p>" + escape(text).replace("\n", "<br>") + "</p>",
        "is_reply": 1, "linked_message": message.name, "is_bot_message": 1, "bot": bot.raven_user,
        "json": {"voice_transcript": message.name},
    })
    with allow_marker(message.channel_id, message.name, bot.raven_user):
        document.insert()
    return document.name


def _check_job_agent(job):
    agent = _speech_agent()
    if agent.name != job.agent or agent.stt_model != job.model:
        denied()
    return agent


def _same_attempt(current, job):
    return current and current.status == PENDING and current.modified == job.modified


def _failed(job, error):
    current = _get(job.name, lock=True)
    if _same_attempt(current, job):
        _update(job.name, status=FAILED)
    frappe.logger("dinext_huf_raven").info(
        "Voice recognition for %s ended with %s", job.name, type(error).__name__
    )


def run(name):
    job = _get(name)
    if not job or job.status != PENDING:
        return
    publishing = False
    try:
        with bridge.employee_context(job.requester):
            user = dictation._employee()
            _message, file_doc = _target(job.channel_id, user, job.message_id, job.file_id, write=True)
            if not _matches_source(job, file_doc):
                denied()
            text = _recognize(_check_job_agent(job), file_doc, job.language)
            message, current_file = _target(
                job.channel_id, user, job.message_id, job.file_id, write=True, lock=True,
            )
            if not _matches_source(job, current_file) or fingerprint(current_file) != fingerprint(file_doc):
                denied()
            agent = _check_job_agent(job)
            current = _get(name, lock=True)
            if not _same_attempt(current, job):
                return
            if not text:
                _update(name, status=FAILED)
            elif message:
                bot = _publish_bot(agent)
                publishing = True
                reply = _publish(message, bot, text)
                _update(name, status=DONE, reply_message=reply)
            else:
                _update(name, status=DONE, transcript=text)
    except (frappe.PermissionError, frappe.DoesNotExistError, frappe.ValidationError) as error:
        if publishing:
            raise
        _failed(job, error)


def _delete_reply(job):
    reply = _reply(job) if job.message_id else None
    if reply:
        # The owning source has already passed normal Raven/Frappe permission.
        frappe.delete_doc("Raven Message", reply, ignore_permissions=True)


def _remove_job(job):
    _delete_reply(job)
    frappe.db.delete(JOB, {"name": job.name})


def on_message_trash(message, _method=None):
    if message.message_type != "Voice" or not frappe.db.table_exists(JOB):
        return
    key = _job_key(message.name, None, message.channel_id, message.owner)
    job = _get(key, lock=True)
    if job:
        _remove_job(job)


def on_message_update(message, _method=None):
    before = message.get_doc_before_save()
    if before and before.message_type == "Voice" and (before.file != message.file or message.message_type != "Voice"):
        on_message_trash(before)


def on_file_change(file_doc, method=None):
    if not frappe.db.table_exists(JOB):
        return
    for name in frappe.get_all(JOB, filters={"file_id": file_doc.name}, pluck="name"):
        job = _get(name, lock=True)
        if job and (method == "on_trash" or not _matches_source(job, file_doc)):
            _remove_job(job)


def recover():
    if not frappe.db.table_exists(JOB):
        return
    cutoff = add_days(now_datetime(), -1)
    frappe.db.delete(JOB, {"message_id": ["is", "not set"], "modified": ["<", cutoff]})
    for row in frappe.get_all(
        JOB, filters={"status": PENDING}, fields=["name", "recovery_attempts", "modified"], limit=50,
    ):
        if is_job_enqueued(f"dinext-voice-{row.name}"):
            continue
        if row.modified < cutoff or cint(row.recovery_attempts) >= 3:
            _update(row.name, status=FAILED)
        else:
            _update(row.name, recovery_attempts=cint(row.recovery_attempts) + 1)
            _enqueue(row.name)
