import unittest
from unittest.mock import Mock, patch

import frappe

from dinext_huf_raven import bots


class TestBotEligibility(unittest.TestCase):
    def test_csv_whitespace_does_not_change_the_models_text_capability(self):
        agent = frappe._dict(allow_chat=1, persist_conversation=1, provider="local-llm", model="chat-model")
        provider = frappe._dict(is_local_llm=1, api_base_url="http://localhost:8000")
        db = Mock()
        with patch.object(frappe, "db", db), patch.object(bots, "_document", return_value=provider):
            for modalities, eligible in (
                ("Vision, Text ", True),
                (" Text ,Vision", True),
                ("Image, Vision ", False),
                ("  ", True),
                (None, True),
            ):
                with self.subTest(modalities=modalities):
                    db.get_value.return_value = frappe._dict(
                        provider="local-llm", model_name="chat-model", modalities=modalities,
                    )
                    self.assertIs(bots._configured_for_chat(agent), eligible)
