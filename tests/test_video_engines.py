import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine_updates import EngineUpdates, observe_helper
from media_catalog import MediaManager, H3_ASSETS, h3_models
from multimodal_task_profile import select_task_models
from multimodal_workers import apply_loras, h3_workflow, video
from model_views import engine_progress
from multimodal_profiles import adapter_controls


class VideoEngineTests(unittest.TestCase):
    def test_pairing_only_offers_matching_video_models(self):
        row = {"video_models": ["v1", "v2"], "adapters": [{"name": "test.safetensors",
               "matches": {"v1": "Mismatch", "v2": "Likely compatible", "image": "Likely compatible"}}]}
        html = adapter_controls(row, "video")
        self.assertIn('data-pair-base="v2"', html)
        self.assertEqual(html.count("data-pair-base"), 1)

    def test_bundle_resolution_and_adapter_graph(self):
        name = "minimax_h3_fl2va_example.safetensors"
        info = {"siblings": [{"rfilename": "diffusion_models/" + name}]}
        files, role = next(MediaManager._media_files("video", "example/video", info))
        self.assertEqual(role, "video")
        self.assertEqual(tuple(f[2] for f in files[1:]), H3_ASSETS)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, COMFY_MODEL_DIR=tmp):
            root = Path(tmp)
            adapter = dict(name="example.safetensors", enabled=True, strength=0.45)
            (root / "active_profile.json").write_text(json.dumps(dict(video_model=name, loras=dict(video=[adapter]))))
            for _, _, dest in files:
                self.assertIsNone(select_task_models(root, root)["video_model"])
                (root / dest).parent.mkdir(exist_ok=True)
                (root / dest).touch()
            (root / "loras").mkdir()
            (root / "loras" / adapter["name"]).touch()
            self.assertEqual(h3_models(root), [name])
            selection = select_task_models(root, root)
            self.assertEqual(selection["video_model"], name)
            request = dict(model=name, prompt="lake", width=320, height=192, steps=8, frames=23,
                           fps=24, _profile_loras=selection["loras"], _private=True)
            with patch("multimodal_workers.render_workflow", return_value=({}, b"clip", "video/webm")) as render:
                result, _, _ = video({"request": request}, None)
                graph = render.call_args.args[1]
            self.assertEqual(result["frames"], 39)
            self.assertEqual(graph["10"]["class_type"], "AISwitcherPrivateVideoResult")
            apply_loras(graph, request)
            self.assertEqual(graph["100"]["inputs"]["strength_model"], 0.45)
            for key in ("7", "8"):
                self.assertEqual(graph[key]["inputs"]["model"], ["100", 0])
            self.assertEqual(graph["12"]["class_type"], "LTXVSeparateAVLatent")

    def test_success_timestamp_survives_failed_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = EngineUpdates(tmp + "/test.db", "key")
            with manager.connect() as db:
                for i, status in enumerate(("completed", "failed"), 1):
                    db.execute("INSERT INTO engine_jobs(id, started_at, ended_at, status, stage) VALUES(?,?,?,?,?)",
                               (str(i), str(i), "2026-01-0" + str(i), status, "test"))
            state = manager.status()
            self.assertEqual(state["updated_at"], "2026-01-01")
            self.assertEqual(state["job"]["status"], "failed")
            html = engine_progress(state, {}, {}, {})
            self.assertIn("2026-01-01", html)
            self.assertIn("failed", html)

    def test_strata_pull_with_entrypoint_reports_failure(self):
        state = {"job": {"id": "job", "status": "interrupted", "new_image": "example@sha256:123",
                         "started_at": "2026-01-01T00:00:00Z"}}
        helper = {"Id": "container", "Command": "docker-entrypoint.sh docker pull example@sha256:123",
                  "Created": 1800000000, "Names": ["/local-ai-image-pull-abc"]}
        runtime = {"State": {"Running": False, "Status": "exited", "ExitCode": 1,
                             "FinishedAt": "2026-01-01T00:01:00Z"}}
        with patch("engine_updates.docker_api", side_effect=[[helper], runtime, b""]), patch(
                "engine_updates.docker_stream_text", return_value="crc32 mismatch"):
            result = observe_helper(state, "strata")
        self.assertIn("crc32 mismatch", result["job"]["stage"])
        self.assertEqual(result["job"]["status"], "failed")

    def test_restarted_helper_does_not_claim_success(self):
        state = {"job": {"id": "job", "status": "interrupted"}}
        data = {"State": {"Running": False, "Status": "exited", "ExitCode": 0,
                          "FinishedAt": "2026-01-01T11:22:33Z"}}
        with patch("engine_updates.docker_api", side_effect=[data, b""]):
            result = observe_helper(state, "vllm")
        self.assertIn("11:22:33", result["job"]["stage"])
        self.assertEqual(result["job"]["status"], "interrupted")
