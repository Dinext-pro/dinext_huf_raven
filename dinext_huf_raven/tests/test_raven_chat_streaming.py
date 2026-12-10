import unittest
from unittest.mock import MagicMock, patch

import frappe


class TestRavenChatStreaming(unittest.TestCase):
    def test_collects_only_text_deltas_in_one_private_preview(self):
        from dinext_huf_raven import chat_stream

        async def chunks(**params):
            self.assertEqual(params["agent_name"], "configured-agent")
            yield {"type": "delta", "content": "Hello"}
            yield {"type": "tool_call", "content": "private tool arguments"}
            yield {"type": "delta", "content": " world"}
            yield {"type": "complete", "full_response": "Hello world"}

        event = frappe._dict(name="event", requester_user="employee")
        cache = MagicMock()
        args = {"agent_name": "configured-agent", "client_idempotency_key": "request-key"}
        with patch.object(frappe, "cache", return_value=cache), \
             patch("huf.ai.agent.integration.run_agent_stream", side_effect=chunks):
            chat_stream.run(event, args)
        cache.set_value.assert_called()
        self.assertEqual(cache.set_value.call_args.args[1], "Hello world")
        self.assertNotIn("private tool arguments", str(cache.set_value.call_args_list))
