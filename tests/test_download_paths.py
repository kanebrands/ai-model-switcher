"""Run the shared downloader against local fixtures using the actual command manifests."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from media_catalog import MediaManager
from model_catalog import ModelManager
from model_views import index


class DownloadPaths(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        env = patch.dict(os.environ, dict(MODEL_DIR=temp.name, MODEL_HOST_DIR=temp.name,
                                         MEDIA_MODEL_DIR=temp.name, MEDIA_HOST_DIR=temp.name,
                                         MODEL_NETWORK="test"))
        env.start()
        self.addCleanup(env.stop)
        self.media = MediaManager(str(self.root / "jobs.db"))
        self.payload = b"fixture bytes"
        self.metadata = dict(revision="a"*40, size=len(self.payload),
                             sha256=hashlib.sha256(self.payload).hexdigest())

    def docker(self, method, path, body=None):
        if path.startswith("/containers/create"):
            if body["Cmd"][0] == "python":
                _, _, script, _, target, manifest = body["Cmd"]
                folder = self.root / target.removeprefix("/models/")
                subprocess.run([sys.executable, "-c", script, self.source.as_uri(),
                                str(folder), manifest], check=True, capture_output=True, timeout=10)
            return {"Id": "fixture"}
        if path.endswith("/json"):
            return {"State": {"Running": False, "ExitCode": 0}}

    def test_media_manifests(self):
        for role, folder in [("image", "loras"), ("inpainting", "checkpoints"), ("video", "diffusion_models")]:
            with self.subTest(role=role):
                name = role + ".safetensors"
                (self.source / name).write_bytes(self.payload)
                item = dict(self.metadata, repo="test/models", source=name, destination=folder + "/" + name)
                with self.media.connect() as db:
                    db.execute("INSERT INTO media_jobs VALUES(?,?,?,NULL,'queued','queued',NULL)", (role, role, "now"))
                with patch("media_catalog.docker_api", side_effect=self.docker):
                    self.media._install(role, [item])
                self.assertEqual(self.media.jobs()[0]["status"], "completed", self.media.jobs()[0])
                self.assertEqual((self.root / item["destination"]).read_bytes(), self.payload)

    def test_corrupt_retry_must_pass_checksum(self):
        stage = self.root / "file"
        with self.media.connect() as db:
            db.execute("INSERT INTO media_jobs VALUES('job','a','now',NULL,'running','running',NULL)")
        item = dict(self.metadata, source="file", destination="checkpoints/test.safetensors")
        stage.write_bytes(b"bad")
        with patch("urllib.request.urlopen", return_value=io.BytesIO(b"x"*len(self.payload))):
            with self.assertRaisesRegex(ValueError, "SHA256"):
                self.media._retry_transfer("job", stage, item, "https://huggingface.co/test/model")
        with patch("urllib.request.urlopen", return_value=io.BytesIO(self.payload)):
            self.media._retry_transfer("job", stage, item, "https://huggingface.co/test/model")
        self.assertEqual(stage.read_bytes(), self.payload)

    def test_language_manifest(self):
        manager = ModelManager(str(self.root / "text.db"), "test")
        candidate = dict(id="discovered-test", name="Test", repo="test/fixture", file="test.gguf")
        (self.source / candidate["file"]).write_bytes(self.payload)
        with manager.connect() as db:
            db.execute("INSERT INTO model_jobs(id,candidate_id,started_at,status,stage) VALUES(?,?,?,'queued','queued')",
                       ("job", candidate["id"], "now"))
        with patch("model_catalog.docker_api", side_effect=self.docker), patch.dict("model_catalog.MODELS"), patch.object(manager, "serving_config", return_value={"Cmd": ["serve"]}):
            manager._install("job", candidate, self.metadata, 8192)
        self.assertEqual(manager.jobs()[0]["status"], "completed", manager.jobs()[0])
        self.assertEqual((self.root / manager.installed()[0]["filename"]).read_bytes(), self.payload)

    def test_audio_controls_show_live_and_failed_states(self):
        hardware = dict(gpu="", vram_mib=0, ram_gib=16, disk_free_gib=20)
        jobs = [dict(id=role, request_json=json.dumps(dict(role=role, model=model)),
                     status=status, stage="checking", error="test <failure>")
                for role, model, status in [("speech", "en_US-joe-medium", "failed"),
                                            ("transcription", "tiny", "running")]]
        page = index(hardware, [], [], [], "test", audio_jobs=jobs)
        self.assertIn('data-download="transcription"', page)
        self.assertIn('test &lt;failure&gt;', page)
        self.assertIn('data-operation-monitor=', page)
        self.assertIn('name="model" value="en_US-joe-medium"><button type="submit">Download and install', page)
