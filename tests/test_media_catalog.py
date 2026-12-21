import json
import hashlib
import os
import tempfile
import unittest
from unittest.mock import patch

from media_catalog import MEDIA_CATALOG, MediaManager, estimated_benchmarks, safe_destination
from model_views import index


class MediaCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"MEDIA_MODEL_DIR": self.temp.name,
                                        "MEDIA_HOST_DIR": self.temp.name})
        self.env.start()
        self.manager = MediaManager(self.temp.name + "/jobs.sqlite3")
        self.hardware = {"gpu": "NVIDIA GeForce RTX 3090", "vram_mib": 24576,
                         "ram_gib": 62.7, "disk_free_gib": 100}

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def test_search_finds_non_xl_and_video_variants_and_explains_exclusions(self):
        def repo(name):
            names = {"image": ["example_AIO.safetensors", "example_lora.safetensors"],
                     "video": ["split_files/diffusion_models/wan2.2_i2v_high_noise.safetensors",
                               "split_files/audio_encoders/wav2vec2_large_english_fp16.safetensors", "wan2.2-Q4.gguf", "wan2.2-00001-of-00002.gguf"],
                     "inpainting": ["checkpoints/paint-inpainting.safetensors"],
                     "other": ["model.safetensors"]}
            return {"sha": "a"*40, "siblings": [{"rfilename": path, "size": 2_500_000_000,
                    "lfs": {"sha256": "b"*64}} for path in names[name.split("/")[-1]]]}
        with patch.object(self.manager, "_repo", side_effect=repo):
            for role, count in (("image", 2), ("video", 2), ("inpainting", 1)):
                items = self.manager.search(role, "https://huggingface.co/example/" + role)
                self.assertEqual(len(items), count)
                for item in items:
                    self.assertTrue(safe_destination(item["files"][0][2]))
                    self.assertEqual(self.manager.searched_candidate(item["id"])["role"], role)
            self.assertFalse(self.manager.search("video", "example/other"))
        searches = {role: self.manager.latest_search(role) for role in ("image", "video")}
        page = index(self.hardware, [], [], [], "test", media_search=searches)
        self.assertIn("example_AIO.safetensors", page)
        self.assertIn("No supported file for this tab", page)
        self.assertIn("example/other", page)

    def test_small_untagged_lora_is_not_a_checkpoint(self):
        info = {"sha": "a"*40, "siblings": [{"rfilename": "sample_AIO.safetensors",
                "size": 300_000_000, "lfs": {"sha256": "b"*64}}]}
        with patch.object(self.manager, "_repo", return_value=info), patch("urllib.request.urlopen") as fetch:
            response = fetch.return_value.__enter__.return_value
            response.read.return_value = b'12345678{"layer.lora_down.weight":{"dtype":"F16"}}'
            item, = self.manager.search("image", "example/image")
            response.read.assert_called_once_with(8192)
            self.assertEqual(item["files"][0][2], "loras/sample_AIO.safetensors")
            self.assertEqual(item["profile_role"], "adapter")
            response.read.return_value = b"unknown"
            self.assertFalse(self.manager.search("image", "example/image"))

    def test_search_keeps_wan_companions_and_filters_unverified_files(self):
        rows = [{"rfilename": "wan2.1_t2v_1.3B_fp16.safetensors"}, {"rfilename": "clip.safetensors"}]
        groups = list(self.manager._media_files("video", "owner/Wan2.1", {"siblings": rows}))
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0][0]), 3)
        with patch.object(self.manager, "_repo", return_value={"sha": "a"*40, "siblings": rows}):
            self.assertFalse(self.manager.search("video", "owner/Wan2.1"))
        self.assertIn("Missing verified metadata", self.manager.latest_search("video")["notes"][0][1])

    def test_ten_curated_image_video_bundles_and_safe_paths(self):
        self.assertEqual(len(MEDIA_CATALOG), 13)
        self.assertEqual(sum(item["kind"] == "Image" for item in MEDIA_CATALOG), 9)
        self.assertEqual(sum(item["kind"] == "Inpainting" for item in MEDIA_CATALOG), 1)
        self.assertEqual(sum(item["kind"] == "Video" for item in MEDIA_CATALOG), 3)
        for candidate in MEDIA_CATALOG:
            for _, _, destination in candidate["files"]:
                self.assertTrue(safe_destination(destination), destination)
        self.assertFalse(safe_destination("../checkpoints/model.safetensors"))

    def test_hardware_filter_and_installed_indicator(self):
        def metadata(candidate):
            return [{"destination": candidate["files"][0][2], "size": 2, "sha256": hashlib.sha256(b"ok").hexdigest()}]
        installed = next(item for item in MEDIA_CATALOG if item["id"] == "sdxl-base")
        destination = os.path.join(self.temp.name, installed["files"][0][2])
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        with open(destination, "wb") as stream:
            stream.write(b"ok")
        with patch.object(self.manager, "metadata", side_effect=metadata):
            items = self.manager.recommendations(self.hardware)
            plain = self.manager.recommendations(self.hardware, prefer_ablit=False)
            smaller = self.manager.recommendations({**self.hardware, "vram_mib": 8192})
        self.assertEqual(len(items), 12)
        self.assertIn("z-image-turbo-ablit", {item["id"] for item in items})
        self.assertIn("flux1-dev-ablit-q4", {item["id"] for item in items})
        self.assertNotIn("z-image-turbo", {item["id"] for item in items})
        self.assertIn("z-image-turbo", {item["id"] for item in plain})
        self.assertNotIn("z-image-turbo-ablit", {item["id"] for item in plain})
        self.assertTrue(next(item for item in items if item["id"] == "sdxl-base")["installed"])
        self.assertNotIn("wan22-5b", {item["id"] for item in smaller})
        page = index(self.hardware, [], [], [], "token", media_suggestions=items, comfy_url="http://host:8188")
        self.assertIn('id="tab-image"', page)
        self.assertIn('id="tab-video"', page)
        self.assertIn("30s 720p video", page)
        self.assertIn("30s 1080p video", page)
        self.assertIn("~30–90 min; 6 clips", page)
        self.assertIn("Z-Image Turbo + abliterated Qwen encoder", page)
        self.assertIn("disabled>Installed</button>", page)
        self.assertIn("/models/media/install", page)
        self.assertIn("Open ComfyUI", page)

    def test_estimates_are_not_presented_as_measured_for_other_hardware(self):
        candidate = next(item for item in MEDIA_CATALOG if item["id"] == "wan22-5b")
        self.assertEqual(estimated_benchmarks(candidate, self.hardware)[2], "~30–90 min; 6 clips")
        self.assertEqual(estimated_benchmarks(candidate, {**self.hardware, "gpu": "Unknown GPU"}),
                         ("Uncalibrated",) * 4)

    def test_install_verifies_and_places_file_in_comfyui_folder(self):
        data = b"ok"
        item = {"repo": "test/repo", "source": "weights.safetensors",
                "destination": "checkpoints/weights.safetensors", "revision": "a" * 40,
                "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        with self.manager.connect() as db:
            db.execute("INSERT INTO media_jobs(id,candidate_id,started_at,status,stage) VALUES(?,?,?,?,?)",
                       ("test-job", "sdxl-base", "2026-11-08", "queued", "queued"))

        def docker(method, path, body=None):
            if path.startswith("/containers/create"):
                self.assertIn("/models/.media_downloads/test-job/test--repo", body["Cmd"])
                self.assertEqual(json.loads(body["Cmd"][-1]), [{"path": item["source"], "size": len(data)}])
                return {"Id": "download"}
            if path == "/containers/download/start":
                stage = os.path.join(self.temp.name, ".media_downloads/test-job/test--repo/weights.safetensors")
                os.makedirs(os.path.dirname(stage), exist_ok=True)
                with open(stage, "wb") as stream:
                    stream.write(data)
            if path == "/containers/download/json":
                return {"State": {"Running": False, "ExitCode": 0}}
            return None

        with patch("media_catalog.docker_api", side_effect=docker):
            self.manager._install("test-job", [item])
        with open(os.path.join(self.temp.name, item["destination"]), "rb") as stream:
            self.assertEqual(stream.read(), data)
        self.assertEqual(self.manager.jobs()[0]["status"], "completed")
        self.assertEqual(self.manager.owned()[0]["candidate_id"], "sdxl-base")
        with self.assertRaisesRegex(ValueError, "Select a different model"):
            self.manager.uninstall("sdxl-base", ("weights.safetensors",))
        self.manager.uninstall("sdxl-base")
        self.assertFalse(os.path.exists(os.path.join(self.temp.name, item["destination"])))
        self.assertFalse(self.manager.owned())


if __name__ == "__main__":
    unittest.main()
