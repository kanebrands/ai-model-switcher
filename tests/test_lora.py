import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from image_edit import workflow
from media_catalog import MediaManager, MEDIA_BY_ID, compare_adapter
from model_views import base_options
from multimodal_profiles import adapter_key, page, profile_rows, recommend, selected_choices, set_adapters
from multimodal_task_profile import select_task_models
from multimodal_workers import apply_loras, sdxl_workflow, wan21_workflow


class AdapterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, dict(COMFY_MODEL_DIR=tmp.name, MEDIA_MODEL_DIR=tmp.name,
                                          MEDIA_HOST_DIR=tmp.name))
        env.start()
        self.addCleanup(env.stop)
        for folder in ("loras", "checkpoints", "diffusion_models"):
            (self.root / folder).mkdir()
        self.items = [dict(name=n + ".safetensors", strength=s, enabled=True)
                      for n, s in (("a", 0.5), ("b", -0.25))]
        for item in self.items:
            (self.root / "loras" / item["name"]).touch()
        self.media = MediaManager(str(self.root / "test.db"))
        self.base = "studioSDXL.safetensors"
        (self.root / "checkpoints" / self.base).touch()

    def test_images_masked_edits_and_video(self):
        graphs = {"image": sdxl_workflow("test", self.base, 512, 512, 10),
                  "inpainting": workflow(self.base, "a", "mask", "test", 12),
                  "video": wan21_workflow("test", 512, 512, 17, 16, 30, self.base)}
        for role, graph in graphs.items():
            with self.subTest(role=role):
                apply_loras(graph, {"_profile_loras": {role: {"base": self.base, "items": self.items}}})
                self.assertEqual(graph["101"]["inputs"]["model"], ["100", 0])
                self.assertEqual(graph["101"]["inputs"]["strength_model"], -0.25)
                if role == "video":
                    self.assertEqual(graph["101"]["class_type"], "LoraLoaderModelOnly")
                    self.assertEqual(graph["7"]["inputs"]["model"], ["101", 0])
                    self.assertEqual(graph["4"]["inputs"]["clip"], ["2", 0])
                else:
                    self.assertEqual(graph["101"]["inputs"]["clip"], ["100", 1])
                    for node in graph.values():
                        if node["class_type"] == "CLIPTextEncode":
                            self.assertEqual(node["inputs"]["clip"], ["101", 1])
                        if node["class_type"] == "KSampler":
                            self.assertEqual(node["inputs"]["model"], ["101", 0])
                        if node["class_type"] == "VAEDecode":
                            self.assertEqual(node["inputs"]["vae"], ["4", 2])

    def test_worker_rejects_invalid_paths_strength_and_changed_base(self):
        for name, strength, base in [("../a.safetensors", 1, self.base), ("a.safetensors", 3, self.base),
                                     ("missing.safetensors", 1, self.base), ("a.safetensors", 1, "different")]:
            with self.assertRaises(ValueError):
                apply_loras(sdxl_workflow("test", self.base, 512, 512, 10),
                            {"_profile_loras": {"image": {"base": base, "items": [dict(name=name, strength=strength)]}}})

    def test_profile_round_trip_and_enabled_filter(self):
        rows = recommend({"ram_gib": 128, "vram_mib": 24576}, ["text"], True, True, [self.base], "text")
        row = profile_rows(rows, {})[0]
        row["adapters"] = self.media.adapters([])
        key = adapter_key("image", "a.safetensors")
        self.assertIn("enable_" + key, page([row], None, {}, "test"))
        set_adapters(row, {"enable_" + key: ["on"], "strength_" + key: ["0.65"],
                           "strength_" + adapter_key("image", "b.safetensors"): ["0.25"]})
        saved = selected_choices(row)
        self.assertEqual(len(saved["loras"]["image"]), 2)
        restored = profile_rows(rows, {"saved": {"general": saved}})[0]
        (self.root / "active_profile.json").write_text(json.dumps(restored))
        stacks = select_task_models(self.root, self.root)["loras"]
        self.assertEqual(stacks["image"]["items"], [dict(name="a.safetensors", enabled=True, strength=0.65)])

    def test_bad_pair_and_invalid_strength_blocked(self):
        key = adapter_key("image", "a.safetensors")
        row = dict(image_checkpoint=self.base, adapters=[dict(name="a.safetensors", matches={self.base:"Mismatch"})])
        for fields in [{"enable_" + key: ["on"]}, {"strength_" + key: ["nan"]}]:
            with self.assertRaises(ValueError):
                set_adapters(row.copy(), fields)
        self.assertTrue(compare_adapter({}, {}, "SDXL", "SD 1.5").startswith("Mismatch"))
        self.assertTrue(compare_adapter({"layer.lora_A.weight": [4, 32]}, {"layer.weight": [16, 64]}, "", "").startswith("Mismatch"))

    def test_adapter_to_base_lookup(self):
        repo = "studio/sdxl-base"
        def metadata(name):
            base = name == repo
            return {"sha": "a"*40, "pipeline_tag": "text-to-image", "tags": [] if base else ["lora"],
                    "cardData": {} if base else {"base_model": repo},
                    "siblings": [dict(rfilename="studioXL.safetensors" if base else "adapter_model.safetensors",
                                      size=2_000_000_000 if base else 20_000_000, lfs=dict(sha256="a"*64))]}
        with patch.object(self.media, "_repo", side_effect=metadata):
            adapter, = self.media.search("image", "studio/style")
            self.assertEqual(adapter["adapter"], {"family": "SDXL", "bases": [repo]})
            self.assertFalse(self.media.search("image", "studio/style", bases_only=True))
            base, = self.media.search("image", repo, bases_only=True)
            self.assertTrue(base["files"][0][2].startswith("checkpoints/"))
            self.assertEqual(self.media.searched_candidate(base["id"])["repo"], repo)
        suggestion = dict(MEDIA_BY_ID["sdxl-base"], download_gb=6)
        html = base_options(adapter["adapter"], "image", "token", [suggestion], [])
        self.assertIn("Find base files", html)
        self.assertIn("Download and install base", html)
        self.assertIn('value="sdxl-base"', html)
