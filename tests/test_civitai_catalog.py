"""Civitai metadata and staged-download safeguards."""
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from civitai_catalog import CivitaiCatalog, candidate_from_model


def model(role="image"):
    payload = b"checkpoint"
    return {"id": 123, "name": "Example SDXL", "type": "Checkpoint", "modelVersions": [{
        "id": 456, "baseModel": "Wan Video" if role == "video" else "SDXL 1.0", "files": [{
            "id": 789, "name": "exampleSDXL.safetensors", "type": "Model", "primary": True,
            "sizeKB": 123456.0, "hashes": {"SHA256": hashlib.sha256(payload).hexdigest()},
            "metadata": {"format": "SafeTensor"}, "virusScanResult": "Success",
            "downloadUrl": "https://civitai.com/api/download/models/456"}]}]}


class CivitaiCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.catalog = CivitaiCatalog(str(root / "catalog.db"), root / "models", root / "token")
        self.catalog.model_dir.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def test_classifies_and_rejects_unverifiable_files(self):
        image = candidate_from_model(model(), "image")
        self.assertTrue(image["profile_ready"])
        self.assertEqual(image["destination"], "checkpoints/exampleSDXL.safetensors")
        self.assertIsNone(candidate_from_model(model(), "video"))
        video = candidate_from_model(model("video"), "video")
        self.assertEqual(video["destination"], "diffusion_models/exampleSDXL.safetensors")
        unsafe = model()
        unsafe["modelVersions"][0]["files"][0]["name"] = "../escape.safetensors"
        self.assertIsNone(candidate_from_model(unsafe, "image"))
        unsafe = model()
        unsafe["modelVersions"][0]["files"][0]["hashes"].clear()
        self.assertIsNone(candidate_from_model(unsafe, "image"))

    def test_search_and_key_storage(self):
        with patch.object(self.catalog, "_request", return_value={"items": [model(), model("video")]}):
            found = self.catalog.search("image", "example")
        self.assertEqual(len(found), 1)
        self.assertEqual(self.catalog.latest("image")["items"][0]["id"], found[0]["id"])
        self.catalog.save_token("secret-token")
        self.assertTrue(self.catalog.token_set())
        self.assertEqual(os.stat(self.catalog.token_path).st_mode & 0o777, 0o600)
        self.catalog.save_token("")
        self.assertFalse(self.catalog.token_set())

    def test_verified_install_and_uninstall(self):
        item = candidate_from_model(model(), "image")
        item["size_kb"] = len(b"checkpoint") / 1024
        with self.catalog.connect() as db:
            db.execute("INSERT INTO civitai_searches VALUES(?,?,?,?,?,?)",
                       ("search", "image", "example", "2026-11-28", json.dumps([item]), None))
            db.execute("INSERT INTO civitai_jobs VALUES(?,?,?,?,?,?,?,?)",
                       ("job", item["id"], "image", "queued", "queued", "2026-11-28", None, None))
        opener = type("Opener", (), {"open": lambda self, request, timeout: io.BytesIO(b"checkpoint")})()
        version = {"files": [{"id": item["file_id"], "name": item["file"],
                              "hashes": {"SHA256": item["sha256"]}}]}
        with patch.object(self.catalog, "_request", return_value=version), \
             patch("civitai_catalog.urllib.request.build_opener", return_value=opener):
            self.catalog._install("job", item)
        self.assertEqual(self.catalog.jobs()[0]["status"], "completed")
        self.assertEqual(len(self.catalog.installed()), 1)
        self.assertEqual(self.catalog.installed()[0]["profile_ready"], 1)
        with self.assertRaisesRegex(ValueError, "Select a different model"):
            self.catalog.uninstall(item["id"], (item["file"],))
        self.catalog.uninstall(item["id"])
        self.assertFalse(self.catalog.installed())


if __name__ == "__main__":
    unittest.main()
