import os
import tempfile
import unittest
from unittest.mock import patch

from model_catalog import ModelManager
from model_views import index as models_page
from vllm_updates import VllmUpdates, image_for


class VllmUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"MODEL_DIR": self.temp.name,
                                        "MODEL_HOST_DIR": self.temp.name,
                                        "MODEL_NETWORK": "local-ai_ai_internal"})
        self.env.start()
        self.manager = ModelManager(self.temp.name + "/catalog.db", "test")
        self.updater = VllmUpdates(self.manager.path, self.manager)
        self.hardware = {"gpu": "NVIDIA RTX 3090", "gpu_provider": "nvidia",
                         "vram_mib": 24576, "ram_gib": 128, "disk_free_gib": 100}

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def test_detects_platform_specific_image_and_offers_update(self):
        self.assertEqual(image_for(self.hardware), ("cuda", "vllm/vllm-openai:latest"))
        self.assertTrue(image_for({"gpu_provider": "amd"})[1].startswith("vllm/vllm-openai-cpu:"))
        with patch.object(self.manager, "hardware", return_value=self.hardware), \
             patch.object(self.updater, "local_image_id", return_value="sha256:" + "a" * 64), \
             patch.object(self.updater, "local_digest", return_value="sha256:" + "a" * 64), \
             patch("vllm_updates.docker_hub_digest", return_value="sha256:" + "b" * 64):
            self.updater._check()
        self.assertTrue(self.updater.status()["update_available"])
        self.assertEqual(self.updater.status()["variant"], "cuda")
        page = models_page(self.hardware, [], [], [], "csrf", vllm=self.updater.status())
        self.assertIn('action="/models/vllm/update"', page)
        self.assertIn('action="/models/vllm/check"', page)
        self.assertIn("vLLM updates", page)

    def test_same_digest_hides_update_button(self):
        digest = "sha256:" + "a" * 64
        with patch.object(self.manager, "hardware", return_value=self.hardware), \
             patch.object(self.updater, "local_image_id", return_value=digest), \
             patch.object(self.updater, "local_digest", return_value=digest), \
             patch("vllm_updates.docker_hub_digest", return_value=digest):
            self.updater._check()
        self.assertFalse(self.updater.status()["update_available"])
        page = models_page(self.hardware, [], [], [], "csrf", vllm=self.updater.status())
        self.assertNotIn('action="/models/vllm/update"', page)

    def test_failed_active_readiness_rolls_back_image(self):
        old = "sha256:" + "a" * 64
        with self.updater.connect() as db:
            db.execute("INSERT INTO vllm_update_jobs(id,started_at,status,stage,variant,old_image) "
                       "VALUES(?,?,?,?,?,?)", ("test", "2026-12-02T00:00:00Z", "running", "queued", "cuda", old))
        with patch.object(self.updater, "_active_builtin", return_value="qwen4b"), \
             patch.object(self.updater, "_helper") as helper, \
             patch.object(self.updater, "local_image_id", return_value="sha256:" + "b" * 64), \
             patch.object(self.updater, "_wait_ready", return_value=False), \
             patch.object(self.updater, "check_async"):
            self.updater._update("test", "cuda", "vllm/vllm-openai:latest", old)
        self.assertEqual([call.args[0] for call in helper.call_args_list], ["apply", "rollback"])
        self.assertEqual(self.updater.status()["job"]["status"], "failed")
        self.assertIn("restored", self.updater.status()["job"]["error"])


if __name__ == "__main__":
    unittest.main()
