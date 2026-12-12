"""Verify real corporate SpeechKit through the normal Raven worker queue."""

import re
import subprocess
import time
import wave
from contextlib import contextmanager
from pathlib import Path

import frappe
from frappe.utils.background_jobs import is_job_enqueued
from frappe.utils.file_manager import save_file
from raven.api.conversation_extensions import get_voice_transcription, start_voice_transcription
from raven.api.raven_message import send_message_with_attachments

from dinext_huf_raven import bridge
from dinext_huf_raven.tests.corporate_acceptance import fixture

EXPECTED = re.compile("проверка связи|голосовой ввод работает", re.IGNORECASE)


def _wait(job_id, user):
    until = time.monotonic() + 180
    while time.monotonic() < until:
        frappe.db.rollback()
        with bridge.employee_context(user):
            value = get_voice_transcription(job_id=job_id)
        if value["status"] == "done":
            return value
        if value["status"] == "failed":
            raise AssertionError("The corporate speech worker reported a failed job.")
        time.sleep(0.5)
    raise AssertionError("The scheduled voice job did not finish.")


def _fixture_audio():
    root = Path(frappe.get_app_path("dinext_huf_raven")).parent
    recording = root / "cypress" / "fixtures" / "russian-dictation.wav"
    with wave.open(str(recording), "rb") as audio:
        seconds = audio.getnframes() / audio.getframerate()
    return recording.read_bytes(), seconds


def _service(unit, *action):
    return subprocess.run(
        ["systemctl", "--user", *action, unit], check=True, capture_output=True, text=True, timeout=120,
    ).stdout.strip()


@contextmanager
def _pause_worker(unit):
    if not unit:
        yield lambda _job, _user: None
        return
    before = int(_service(unit, "show", "--property=MainPID", "--value"))
    assert before > 0 and _service(unit, "is-active") == "active"
    resumed = False

    def resume(job_id, user):
        with bridge.employee_context(user):
            pending = get_voice_transcription(job_id=job_id)
        assert pending["status"] == "pending" and is_job_enqueued(f"dinext-voice-{job_id}")
        _service(unit, "start")
        assert _service(unit, "is-active") == "active"
        assert int(_service(unit, "show", "--property=MainPID", "--value")) not in {0, before}
        nonlocal resumed
        resumed = True

    try:
        _service(unit, "stop")
        yield resume
    finally:
        if not resumed:
            _service(unit, "start")


def run(worker_unit=None):
    """Run with the fixture; optionally restart its configured systemd long worker."""
    with fixture() as state:
        author, reader = state.users
        content, duration = _fixture_audio()
        draft_file = posted = None
        draft = None
        try:
            with bridge.employee_context(author):
                draft_file = save_file(f"raven-voice-{state.tag}.wav", content, None, None, is_private=1)
                draft = start_voice_transcription(state.channel, file_id=draft_file.name)
                frappe.db.commit()
            draft_text = _wait(draft["job_id"], author)["text"]
            assert EXPECTED.search(draft_text), repr(draft_text)
            with bridge.employee_context(author):
                rows = send_message_with_attachments(
                    state.channel,
                    files=[{"file_url": draft_file.file_url, "voice": {"duration": duration, "waveform": []}}],
                )
                posted = next(row.name for row in rows if row.message_type == "Voice")
                frappe.db.commit()
            with _pause_worker(worker_unit) as resume:
                with bridge.employee_context(author):
                    first = start_voice_transcription(state.channel, message_id=posted)
                    frappe.db.commit()
                with bridge.employee_context(reader):
                    second = start_voice_transcription(state.channel, message_id=posted)
                    frappe.db.commit()
                assert first["job_id"] == second["job_id"]
                resume(first["job_id"], reader)
            data = _wait(first["job_id"], reader)
            assert data["message"]["message_type"] == "Text"
            assert data["message"]["channel_id"] == state.channel and data["message"]["linked_message"] == posted
            assert EXPECTED.search(data["message"]["content"])
            reply_filters = {
                "channel_id": state.channel, "linked_message": posted, "message_type": "Text", "is_bot_message": 1,
            }
            replies = frappe.get_all("Raven Message", filters=reply_filters, pluck="name")
            assert replies == [data["reply_message"]], replies
            with bridge.employee_context(author):
                frappe.delete_doc("Raven Message", posted)
                frappe.db.commit()
            assert not frappe.db.exists("Raven Message", reply_filters)
            return {
                "draft_recognized_by_worker": True, "published_voice_recognized_by_worker": True,
                "second_employee_can_read": True, "duplicate_job_has_one_reply": True,
                "reply_removed_with_original": True,
                **({"normal_worker_restarted_with_pending_job": True} if worker_unit else {}),
            }
        finally:
            frappe.db.rollback()
            if posted and frappe.db.exists("Raven Message", posted):
                with bridge.employee_context(author):
                    frappe.delete_doc("Raven Message", posted)
            if draft and draft.get("job_id"):
                frappe.db.delete("Dinext Voice Job", {"name": draft["job_id"], "requester": author})
            if draft_file and frappe.db.exists("File", draft_file.name):
                frappe.delete_doc("File", draft_file.name, ignore_permissions=True)
            frappe.db.commit()
