import unittest

import frappe

from dinext_huf_raven import voice_provenance


class TestVoiceProvenance(unittest.TestCase):
    def test_user_cannot_claim_transcript_marker(self):
        outgoing = frappe._dict(
            name="inbound", channel_id="channel", linked_message="source", bot="bot",
            is_reply=1, is_bot_message=1, json={"voice_transcript": "source", "other": "kept"},
            is_new=lambda: True,
        )
        voice_provenance.sanitize_marker(outgoing)
        self.assertEqual(outgoing.json, {"other": "kept"})

    def test_bound_publication_keeps_the_marker(self):
        outgoing = frappe._dict(
            name="reply", channel_id="channel", linked_message="source", bot="bot",
            is_reply=1, is_bot_message=1, json={"voice_transcript": "source"},
            is_new=lambda: True,
        )
        with voice_provenance.allow_marker("channel", "source", "bot"):
            voice_provenance.sanitize_marker(outgoing)
        self.assertEqual(outgoing.json, {"voice_transcript": "source"})

    def test_source_fingerprint_changes_with_content(self):
        file_doc = frappe._dict(name="clip", file_url="/private/files/clip.ogg", content_hash="old")
        before = voice_provenance.fingerprint(file_doc)
        file_doc.content_hash = "new"
        self.assertNotEqual(before, voice_provenance.fingerprint(file_doc))
