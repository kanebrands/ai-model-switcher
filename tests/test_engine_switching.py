"""Strata selection, engine metrics, and per-engine benchmark grouping."""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from benchmark_views import combined_runs, index
from engine_runtime import parse_prometheus, strata_family, strata_image
with patch.dict(os.environ, {"BENCHMARK_API_KEY": "legacy-test-key"}):
    from fairness_gateway import list_model_alias, resolve_model_alias
from model_catalog import ModelManager
from model_views import activate_form, selectable_engines


class EngineSwitchingTests(unittest.TestCase):
    def test_strata_is_offered_only_for_documented_single_gguf_families(self):
        self.assertEqual(strata_family("owner/Huihui-Qwen3.6-35B-A3B-GGUF", "model.Q3_K.gguf", "gguf"), "qwen36")
        self.assertEqual(strata_family("unsloth/Inkling-2-Mini-GGUF", "Inkling-2-Mini-UD-Q4_K_XL.gguf", "gguf"), "inkling-2-mini")
        self.assertIsNone(strata_family("ggml-org/Inkling-2-Mini-GGUF", "Inkling-2-Mini-NVFP4.gguf", "gguf"))
        self.assertIsNone(strata_family("owner/Unknown-GGUF", "model.gguf", "gguf"))
        self.assertIsNone(strata_family("owner/Huihui-Qwen3.6-35B-A3B-GGUF", "model.gguf", "gguf-sharded"))
        hardware = {"gpu": "RTX 3090", "gpu_provider": "nvidia", "driver_version": "580.178.04"}
        self.assertIn("cuda13", strata_image(hardware))
        item = {"candidate_id": "example", "alias": "local-example", "format": "gguf", "engine": "llama_cpp",
                "repo": "owner/Huihui-Qwen3.6-35B-A3B-GGUF", "filename": "model.Q3_K.gguf"}
        self.assertEqual(selectable_engines(item, hardware), ("llama_cpp", "strata"))
        self.assertIn('value="strata"', activate_form(item, "token", hardware))
        item["repo"] = "owner/Unknown-GGUF"
        self.assertEqual(selectable_engines(item, hardware), ("llama_cpp",))
        self.assertNotIn('value="strata"', activate_form(item, "token", hardware))
        item["format"] = "safetensors"
        self.assertEqual(selectable_engines(item, hardware), ("vllm",))

    def test_strata_container_uses_existing_model_read_only_and_private_data(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "MODEL_DIR": folder, "MODEL_HOST_DIR": folder, "MODEL_NETWORK": "local-ai_ai_internal"}):
            manager = ModelManager(folder + "/benchmarks.db", "x" * 24)
            config = manager.serving_config("model.Q3_K.gguf", "local-example", 32768,
                engine="strata", repo="owner/Huihui-Qwen3.6-35B-A3B-GGUF",
                hardware={"gpu": "RTX 3090", "gpu_provider": "nvidia", "driver_version": "580.178.04"})
        self.assertIn("FAMILY=qwen36", config["Env"])
        self.assertIn("MODEL_PATH=/models/model.Q3_K.gguf", config["Env"])
        self.assertIn("CONTEXT=32768", config["Env"])
        self.assertEqual(config["HostConfig"]["NetworkMode"], "local-ai_ai_internal")
        self.assertTrue(any(bind.endswith(":/models:ro") for bind in config["HostConfig"]["Binds"]))
        self.assertNotIn("PortBindings", config["HostConfig"])

    def test_public_aliases_map_to_strata_internal_id(self):
        raw = json.dumps({"data": [{"id": "strata", "object": "model"}]}).encode()
        listed = json.loads(list_model_alias(raw, "strata", "local-example"))
        self.assertEqual({item["id"] for item in listed["data"]},
                         {"strata", "local-example", "local-llm-api"})
        for alias in ("local-example", "local-llm-api"):
            result = json.loads(resolve_model_alias(json.dumps({"model": alias}).encode(),
                                                      "application/json", "strata", "local-example"))
            self.assertEqual(result["model"], "strata")

    def test_metric_parsing_is_engine_specific(self):
        raw = "llamacpp:predicted_tokens_seconds 73.5\nstrata:live_tok_s 101\n"
        self.assertEqual(list(parse_prometheus(raw, "llama_cpp")), ["llamacpp:predicted_tokens_seconds"])
        self.assertEqual(list(parse_prometheus(raw, "strata")), ["strata:live_tok_s"])

    def test_same_model_benchmarks_are_separate_by_engine(self):
        runs = [{"id": name, "model_id": "local-example", "started_at": f"2026-12-02T00:00:0{i}Z",
                 "status": "completed", "results_json": "{}", "system_json": json.dumps({"engine": engine})}
                for i, (name, engine) in enumerate((("one", "llama_cpp"), ("two", "strata")))]
        self.assertEqual(len(combined_runs(runs)), 2)
        page = index(runs, "csrf")
        self.assertIn("llama.cpp", page)
        self.assertIn("Strata", page)
        self.assertIn("engine=strata", page)


if __name__ == "__main__":
    unittest.main()
