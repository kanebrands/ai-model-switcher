"""Queue recovery, ownership, and hardware-based task recipes."""
import tempfile
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import os
import re

from multimodal_jobs import JobStore, CPU_KINDS, GPU_KINDS
from multimodal_profiles import recommend, save, load, load_library, save_library, profile_rows, text_fit, page
from multimodal_task_profile import select_task_models
from multimodal_workers import wan21_workflow, video, render_workflow, speech, install_audio_model
with patch.dict(os.environ, {"BENCHMARK_API_KEY": "multimodal-test-key"}):
    from fairness_gateway import is_media_route


class MultimodalTests(unittest.TestCase):
    def test_profile_page_renders_planner_install_control(self):
        rendered = page([], None, {"gpu": "CPU only", "ram_gib": 16}, "csrf",
                        planner_installed=False, planner_state="not created")
        self.assertIn("Download and install CPU planner", rendered)
        self.assertNotIn("{planner_install}", rendered)

    def test_every_profile_has_one_model_control_per_table_row(self):
        rows = profile_rows(recommend({"ram_gib": 128, "vram_mib": 24576}, ["qwen4b"], True,
                                      True, ["studioSDXL.safetensors", "studio-inpaint.safetensors"],
                                      "qwen4b", ["wan2.1_t2v_1.3B_fp16.safetensors"]),
                            {"saved": {}, "custom": {}})
        rendered = page(rows, None, {"gpu": "Test GPU", "ram_gib": 128}, "csrf", planner_installed=True)
        self.assertEqual(rendered.count('class="card profile-tabs-card"'), 1)
        self.assertEqual(rendered.count('class="profile-panel"'), len(rows))
        self.assertEqual(rendered.count('role="tab"'), len(rows))
        self.assertIn('aria-controls="profile-panel-general"', rendered)
        self.assertIn('aria-controls="profile-panel-audio"', rendered)
        self.assertIn('<section class="profile-panel" id="profile-panel-general" role="tabpanel" aria-labelledby="profile-tab-general">', rendered)
        self.assertIn('/assets/operation_poll.js?v=profiles-3', rendered)
        self.assertIn('<section class="card recent-jobs" data-recent-jobs><h2>Recent jobs</h2>', rendered)
        tables = re.findall(r'<table class="profile-model-table">(.*?)</table>', rendered, re.S)
        self.assertEqual(len(tables), len(rows))
        for table in tables:
            self.assertEqual(table.count('<tr>'), 7)  # Header and six task rows.
            self.assertEqual(table.count('<select '), 6)
            for name in ("text_mode", "checkpoint", "edit_checkpoint", "video_model", "asr_model", "tts_model"):
                self.assertEqual(table.count(f'name="{name}"'), 1)

    def test_speech_uses_selected_piper_model(self):
        with tempfile.TemporaryDirectory() as folder, \
             patch.dict(os.environ, {"PIPER_VOICE_DIR": folder}), \
             patch("multimodal_workers.run") as run:
            voice = Path(folder) / "en_US-lessac-medium.onnx"
            voice.touch()
            (Path(folder) / "en_US-lessac-medium.onnx.json").touch()
            def synthesize(command, timeout=180):
                if "--output-file" in command:
                    Path(command[command.index("--output-file") + 1]).write_bytes(b"RIFF-test")
                return b""
            run.side_effect = synthesize
            result, audio, mime = speech({"request": {"input": "Hello", "model": "en_US-lessac-medium"}})
            self.assertEqual((result["model"], audio, mime),
                             ("en_US-lessac-medium", b"RIFF-test", "audio/wav"))
            self.assertEqual(run.call_count, 1)

    def test_audio_install_rejects_arbitrary_model(self):
        with self.assertRaisesRegex(ValueError, "Unsupported audio model"):
            install_audio_model({"request": {"role": "transcription", "model": "remote-code"}})

    def test_speech_model_follows_active_profile(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "active_profile.json").write_text(json.dumps(
                {"id": "audio", "tts_model": "en_US-joe-medium"}))
            self.assertEqual(select_task_models(root, root)["tts_model"], "en_US-joe-medium")

    def test_durable_queue_owner_scope_and_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "jobs.sqlite3"
            artifacts = Path(folder) / "artifacts"
            store = JobStore(db, artifacts)
            first = store.submit("key-a", "pdf", {"ocr": True}, b"%PDF-example")
            second = store.submit("key-b", "speech", {"input": "hi"})
            self.assertEqual(store.get(first["id"], "key-b"), None)
            self.assertEqual(store.input(first), b"%PDF-example")
            self.assertEqual([job["id"] for job in store.list("key-a")], [first["id"]])
            claimed = store.claim(CPU_KINDS)
            self.assertEqual(claimed["id"], first["id"])
            self.assertEqual(store.claim(GPU_KINDS), None)
            restarted = JobStore(db, artifacts)
            self.assertEqual(restarted.get(first["id"])["status"], "queued")
            claimed = restarted.claim(CPU_KINDS)
            self.assertEqual(claimed["attempts"], 2)
            restarted.complete(first["id"], {"text": "hello"})
            self.assertEqual(restarted.get(first["id"], "key-a")["result"], {"text": "hello"})
            self.assertFalse((artifacts / (first["id"] + ".input")).exists())
            self.assertEqual(restarted.get(second["id"], "key-a"), None)

    def test_artifact_and_invalid_id(self):
        with tempfile.TemporaryDirectory() as folder:
            store = JobStore(Path(folder) / "jobs.sqlite3", Path(folder) / "artifacts")
            job = store.submit("owner", "speech", {"input": "hi"})
            store.complete(job["id"], {"voice": "en"}, b"RIFFdata", "audio/wav")
            self.assertEqual(store.artifact(store.get(job["id"], "owner")), b"RIFFdata")
            with self.assertRaises(ValueError):
                store.get("../etc/passwd")

    def test_profile_recommendations_follow_detected_hardware(self):
        cpu = recommend({"ram_gib": 16, "vram_mib": 0}, ["cpu-4b", "cpu-tiny"], False, True)
        self.assertEqual(cpu[0]["text_mode"], "cpu-4b")
        self.assertFalse(next(row for row in cpu if row["id"] == "creative")["available"])
        gpu = recommend({"ram_gib": 128, "vram_mib": 24576}, ["qwen4b", "cpu-4b"], True, True,
                        ["sd_xl_base_1.0.safetensors"])
        creative = next(row for row in gpu if row["id"] == "creative")
        self.assertTrue(creative["available"])
        self.assertEqual(creative["text_mode"], "qwen4b")
        self.assertEqual(creative["image_checkpoint"], "sd_xl_base_1.0.safetensors")
        general = next(row for row in gpu if row["id"] == "general")
        self.assertTrue(general["image"])
        self.assertEqual(general["image_checkpoint"], "sd_xl_base_1.0.safetensors")
        self.assertEqual(general["asr_models"], ["tiny", "base", "small"])
        inpaint = recommend({"ram_gib": 128, "vram_mib": 24576}, ["qwen4b"], True, True,
                            ["sd_xl_base_1.0.safetensors", "masked-model.safetensors"], "qwen4b",
                            image_checkpoints=["sd_xl_base_1.0.safetensors"],
                            edit_checkpoints=["masked-model.safetensors"])
        self.assertEqual(inpaint[0]["image_edit_checkpoint"], "masked-model.safetensors")
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "active.json"
            save(target, creative)
            self.assertEqual(load(target)["id"], "creative")

    def test_general_profile_uses_saved_worker_models_without_changing_text(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data, media = root / "data", root / "models"
            data.mkdir()
            for sub in ("checkpoints", "diffusion_models", "text_encoders", "vae"):
                (media / sub).mkdir(parents=True)
            for name in ("studioSDXL.safetensors", "otherSDXL.safetensors", "example-inpainting.safetensors"):
                (media / "checkpoints" / name).touch()
            (media / "diffusion_models" / "wan2.1_t2v_1.3B_fp16.safetensors").touch()
            (media / "text_encoders" / "umt5_xxl_fp8_e4m3fn_scaled.safetensors").touch()
            (media / "vae" / "wan_2.1_vae.safetensors").touch()
            (data / "active_profile.json").write_text('{"id":"general","text_mode":"deepseek","image":false}')
            (data / "profile_library.json").write_text(json.dumps({"saved": {
                "creative": {"image_checkpoint": "studioSDXL.safetensors",
                             "image_edit_checkpoint": "example-inpainting.safetensors"},
                "video": {"video_model": "wan2.1_t2v_1.3B_fp16.safetensors"},
                "documents": {"asr_model": "small"}}}))
            selected = select_task_models(data, media)
            self.assertEqual(selected["image_checkpoint"], "studioSDXL.safetensors")
            self.assertEqual(selected["image_edit_checkpoint"], "example-inpainting.safetensors")
            self.assertEqual(selected["video_model"], "wan2.1_t2v_1.3B_fp16.safetensors")
            self.assertEqual(selected["asr_model"], "small")
            (data / "active_profile.json").write_text('{"id":"general","text_mode":"deepseek",'
                                                       '"image_checkpoint":"otherSDXL.safetensors"}')
            self.assertEqual(select_task_models(data, media)["image_checkpoint"], "otherSDXL.safetensors")

    def test_profile_library_keeps_task_specific_model_choices(self):
        rows = recommend({"ram_gib": 128, "vram_mib": 24576}, ["cpu-4b", "hf-coder"],
                         True, True, ["studio-xl.safetensors", "private-inpaint.safetensors"],
                         "cpu-4b", ["wan21-1b"])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "profiles.json"
            library = load_library(path)
            library["saved"]["creative"] = {"text_mode": "hf-coder", "image_checkpoint": "studio-xl.safetensors",
                                              "image_edit_checkpoint": "private-inpaint.safetensors",
                                              "prefer_ablit": True}
            library["custom"]["custom-test"] = {"base": "documents", "name": "Long documents",
                                                  "selection": {"text_mode": "hf-coder", "asr_model": "small"}}
            save_library(path, library)
            selected = profile_rows(rows, load_library(path))
            creative = next(row for row in selected if row["id"] == "creative")
            custom = next(row for row in selected if row["id"] == "custom-test")
            self.assertEqual(creative["image_edit_checkpoint"], "private-inpaint.safetensors")
            self.assertTrue(creative["prefer_ablit"])
            self.assertEqual(custom["asr_model"], "small")
            self.assertEqual(custom["base"], "documents")
        self.assertGreater(text_fit({"name": "coder abliterated", "features": "coding",
                                     "ablit": True, "context_tokens": 65536}, "code", True),
                           text_fit({"name": "general", "features": "chat"}, "code", True))

    def test_gateway_only_routes_known_task_paths(self):
        self.assertTrue(is_media_route("/v1/documents/parse", "POST"))
        self.assertTrue(is_media_route("/v1/jobs/123/result", "GET"))
        self.assertFalse(is_media_route("/v1/chat/completions", "POST"))
        self.assertFalse(is_media_route("/v1/jobs/123", "POST"))
        self.assertTrue(is_media_route("/v1/videos/generations", "POST"))

    def test_video_profile_requires_complete_bundle_and_validates_job(self):
        hardware = {"ram_gib": 128, "vram_mib": 24576}
        rows = recommend(hardware, ["qwen4b"], True, True, [], "qwen4b")
        self.assertFalse(next(row for row in rows if row["id"] == "video")["available"])
        rows = recommend(hardware, ["qwen4b"], True, True, [], "qwen4b", ["wan21-1b"])
        profile = next(row for row in rows if row["id"] == "video")
        self.assertEqual(profile["video_model"], "wan21-1b")
        self.assertTrue(profile["available"])
        graph = wan21_workflow("a fox running", 512, 512, 33, 16, 30)
        self.assertEqual(graph["10"]["class_type"], "SaveWEBM")
        self.assertEqual(graph["8"]["inputs"]["latent_image"], ["6", 0])
        with self.assertRaisesRegex(ValueError, "512x512"):
            video({"request": {"prompt": "a fox", "model": "wan21-1b", "width": 1024,
                               "height": 1024, "frames": 33, "fps": 16, "steps": 30}}, lambda *a, **k: None)

    def test_video_job_collects_webm_from_comfy_history(self):
        from unittest.mock import MagicMock
        history = {"ref": {"outputs": {"10": {"videos": [{"filename": "clip.webm", "type": "output"}]}}}}
        with patch("multimodal_workers.comfy_request", side_effect=[{"prompt_id": "ref"}, history]), \
             patch("multimodal_workers.urllib.request.urlopen") as open_result:
            response = MagicMock()
            response.__enter__.return_value = response
            response.read.return_value = b"\x1aE\xdf\xa3webm"
            open_result.return_value = response
            result, payload, mime = render_workflow({"id": "job"}, {"10": {}}, lambda *a, **k: None,
                                                     output_extension=".webm")
        self.assertEqual(result["prompt_id"], "ref")
        self.assertEqual(mime, "video/webm")
        self.assertTrue(payload.startswith(b"\x1aE\xdf\xa3"))


if __name__ == "__main__":
    unittest.main()
