"""Routing safety and profile opt-in for the always-loaded CPU planner."""
import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import orchestrator


class OrchestratorTests(unittest.TestCase):
    def test_profile_must_explicitly_enable_handoff(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile.json"
            self.assertIsNone(orchestrator.enabled_profile(path))
            path.write_text(json.dumps({"orchestration_enabled": False}))
            self.assertIsNone(orchestrator.enabled_profile(path))
            path.write_text(json.dumps({"orchestration_enabled": True, "text_mode": "code"}))
            self.assertEqual(orchestrator.enabled_profile(path)["text_mode"], "code")

    def test_image_edit_attachment_routes_to_existing_worker(self):
        encoded = base64.b64encode(b"fake PNG").decode()
        body = {"messages": [{"role": "user", "content": [
            {"type": "text", "text": "Remove the trash can from this photo"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + encoded}},
        ]}]}
        prompt, attachment = orchestrator.chat_input(body)
        task = orchestrator.obvious_task(prompt, attachment)
        self.assertEqual(task, "image_edit")
        self.assertEqual(orchestrator.task_body(task, prompt, attachment, private=True)["data"], encoded)
        self.assertEqual(orchestrator.MEDIA[task], "/v1/images/edits")

    def test_pdf_and_code_take_separate_paths(self):
        encoded = base64.b64encode(b"%PDF-test").decode()
        prompt, attachment = orchestrator.chat_input({"messages": [{"role": "user", "content": [
            {"type": "text", "text": "Read this PDF"},
            {"type": "file", "file": {"file_data": "data:application/pdf;base64," + encoded}},
        ]}]})
        self.assertEqual(orchestrator.obvious_task(prompt, attachment), "pdf")
        self.assertEqual(orchestrator.obvious_task("Debug this Python code", None), "specialist")
        self.assertEqual(orchestrator.obvious_task("Generate an image of a fox", None), "image")
        self.assertEqual(orchestrator.obvious_task("Generate speech audio saying hello", None), "speech")
        self.assertEqual(orchestrator.task_body("speech", "Generate speech audio saying hello", None)["input"], "hello")
        self.assertIsNone(orchestrator.obvious_task("Say hello in one word.", None))

    def test_remote_url_and_missing_attachment_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "remote URLs"):
            orchestrator.chat_input({"messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "http://169.254.169.254/latest"}},
            ]}]})
        with self.assertRaisesRegex(ValueError, "Attach the source"):
            orchestrator.task_body("image_edit", "Edit this image", None)

    def test_small_chat_disables_reasoning_without_mutating_caller(self):
        body = {"messages": [{"role": "user", "content": "Say hello in one word."}]}
        updated = orchestrator.small_chat(body)
        self.assertEqual(updated["messages"][0]["content"], "Say hello in one word.\n/no_think")
        self.assertEqual(body["messages"][0]["content"], "Say hello in one word.")
        self.assertNotIn("speech", orchestrator.TASKS)

    def test_planner_cannot_route_ordinary_chat_to_media(self):
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self, *_):
                return json.dumps({"choices": [{"message": {"content": '{"task":"speech"}'}}]}).encode()
        with patch.object(orchestrator.urllib.request, "urlopen", return_value=Response()):
            self.assertEqual(orchestrator.planner_decision("Say hello in one word.", "test"), "specialist")


if __name__ == "__main__":
    unittest.main()
