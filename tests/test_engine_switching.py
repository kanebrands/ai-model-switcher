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
from model_views import activate_form, compatible_engines, selectable_engines, index as models_page
from engine_updates import StrataUpdates
from model_artifacts import artifact_sets


class EngineSwitchingTests(unittest.TestCase):
    def test_native_qwen4_pack_requires_ple_and_uses_strata_only(self):
        files = [
            {"rfilename": "Qwen4-35B-A3B-Balanced.strata", "size": 22_636_199_936,
             "lfs": {"sha256": "a" * 64}},
            {"rfilename": "Qwen4-35B-A3B-PLE-Q4.gguf", "size": 11_520_226_288,
             "lfs": {"sha256": "b" * 64}},
            {"rfilename": "Qwen4-35B-A3B-PLE-Q8_0.gguf", "size": 21_760_423_792,
             "lfs": {"sha256": "c" * 64}},
            *({"rfilename": "tokenizer/" + name, "size": 1000}
              for name in ("tokenizer.json", "tokenizer_config.json", "chat_template.jinja",
                           "generation_config.json")),
        ]
        entries = artifact_sets(files)
        pack = next(item for item in entries if item["format"] == "strata-pack")
        self.assertEqual(pack["size"], 55_916_854_016)
        self.assertFalse(any(item["format"] == "gguf" for item in entries))
        self.assertFalse(any(item["format"] == "strata-pack" for item in artifact_sets(files[:1])))
        self.assertFalse(any(item["format"] == "strata-pack" for item in artifact_sets(files[:-1])))
        self.assertFalse(any(item["format"] == "strata-pack" for item in artifact_sets(files[:2] + files[3:])))
        hardware = {"gpu": "RTX 3090", "gpu_provider": "nvidia", "driver_version": "580.196.07"}
        item = {"repo": "strata-engine/Qwen4-35B-A3B-Strata", "filename": "hf-discovered-example",
                "format": "strata-pack"}
        self.assertEqual(selectable_engines(item, hardware), ("strata",))
        self.assertEqual(strata_family(item["repo"], pack["file"], pack["format"]), "qwen4-35b-a3b")
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "MODEL_DIR": folder, "MODEL_HOST_DIR": folder, "MODEL_NETWORK": "test"}):
            manager = ModelManager(folder + "/benchmarks.db", "x" * 24)
            os.mkdir(folder + "/hf-discovered-example")
            open(folder + "/hf-discovered-example/Qwen4-35B-A3B-Balanced.strata", "wb").close()
            config = manager.serving_config("hf-discovered-example", "local-qwen4", 32768,
                engine="strata", repo=item["repo"], model_format="strata-pack", hardware=hardware)
            self.assertIn("DRAFTING=off", config["Env"])
            state_dir = config["HostConfig"]["Binds"][1].split(":")[0]
            open(os.path.join(state_dir, "enable-mtp"), "w").close()
            def draft_config():
                return manager.serving_config("hf-discovered-example", "local-qwen4", 32768,
                    engine="strata", repo=item["repo"], model_format="strata-pack", hardware=hardware)["Env"]
            self.assertIn("DRAFTING=off", draft_config())
            directory = os.path.join(state_dir, "Strata-data", "models", "qwen4-35b-a3b")
            os.makedirs(directory)
            with open(os.path.join(directory, "Qwen4-35B-A3B-MTP.strata"), "wb") as f:
                f.write(b"test")
            self.assertIn("DRAFTING=mtp", draft_config())
        self.assertIn("MODEL_PATH=/models/hf-discovered-example", config["Env"])
        binds = config["HostConfig"]["Binds"]
        self.assertIn(folder + ":/models:ro", binds)
        self.assertIn(binds[1].split(":")[0] + "/main:/models/hf-discovered-example/main:rw", binds)
        self.assertIn("MODEL=Balanced", config["Env"])
        self.assertIn("FAMILY=qwen4-35b-a3b", config["Env"])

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
        item["format"] = "gguf-sharded"
        self.assertEqual(selectable_engines(item, hardware), ("llama_cpp",))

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

    def test_compatibility_identifies_installed_images_without_claiming_a_load_test(self):
        hardware = {"gpu": "RTX 3090", "gpu_provider": "nvidia", "driver_version": "580.178.04"}
        images = {"ghcr.io/ggml-org/llama.cpp:server-cuda13", "strata-selected"}
        item = {"repo": "unsloth/Qwen3.6-35B-A3B-MTP-GGUF", "file": "Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf", "format": "gguf"}
        self.assertEqual(compatible_engines(item, hardware, images), "llama.cpp (installed) · Strata (installed)")
        item["format"] = "gguf-sharded"
        self.assertEqual(compatible_engines(item, hardware, images), "llama.cpp (installed)")
        item["format"] = "safetensors"
        self.assertEqual(compatible_engines(item, hardware, images), "vLLM (downloads on use)")

    def test_strata_update_button_is_available_before_first_model(self):
        hardware = {"gpu": "RTX 3090", "gpu_provider": "nvidia", "driver_version": "580.178.04",
                    "vram_mib": 24576, "ram_gib": 128, "disk_free_gib": 100}
        page = models_page(hardware, [], [], [], "token", strata={"update_available": True,
            "installed_models": 0, "checking": False, "busy": False, "flavor": "cuda13", "job": None})
        self.assertIn("Download latest Strata image", page)
        self.assertIn('action="/models/strata/update"', page)

    def test_strata_image_can_be_downloaded_without_a_running_model(self):
        hardware = {"gpu": "RTX 3090", "gpu_provider": "nvidia", "driver_version": "580.178.04"}
        latest = "ghcr.io/niko1221/strata@sha256:" + "b" * 64
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "MODEL_DIR": folder, "MODEL_HOST_DIR": folder, "MODEL_NETWORK": "local-ai_ai_internal"}):
            manager = ModelManager(folder + "/benchmarks.db", "x" * 24)
            updater = StrataUpdates(manager.path, manager)
            with updater.connect() as db:
                db.execute("INSERT INTO strata_update_jobs(id,started_at,status,stage) VALUES(?,?,?,?)",
                           ("download", "2026-12-02T00:00:00Z", "running", "queued"))
            with patch.object(manager, "_ensure_image") as pull, patch.object(updater, "check_async"):
                updater._update("download", hardware, manager.selected_strata_image(hardware), latest)
            pull.assert_called_once_with(latest)
            self.assertEqual(manager.selected_strata_image(hardware), latest)
            self.assertIn("load-test", updater.status()["job"]["stage"])

    def test_strata_update_job_schema_migrates_existing_installation(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "MODEL_DIR": folder, "MODEL_HOST_DIR": folder, "MODEL_NETWORK": "local-ai_ai_internal"}):
            manager = ModelManager(folder + "/benchmarks.db", "x" * 24)
            with manager.connect() as db:
                db.execute("CREATE TABLE strata_update_jobs (id TEXT PRIMARY KEY, started_at TEXT NOT NULL, "
                           "ended_at TEXT, status TEXT NOT NULL, stage TEXT NOT NULL, "
                           "old_image TEXT, new_image TEXT, error TEXT)")
            updater = StrataUpdates(manager.path, manager)
            with updater.connect() as db:
                columns = {row[1] for row in db.execute("PRAGMA table_info(strata_update_jobs)")}
            self.assertTrue({"model_name", "backup_name", "flavor", "was_running"} <= columns)

    def test_strata_update_check_and_live_replacement(self):
        hardware = {"gpu": "RTX 3090", "gpu_provider": "nvidia", "driver_version": "580.178.04"}
        latest = "ghcr.io/niko1221/strata@sha256:" + "b" * 64
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "MODEL_DIR": folder, "MODEL_HOST_DIR": folder, "MODEL_NETWORK": "local-ai_ai_internal"}):
            manager = ModelManager(folder + "/benchmarks.db", "x" * 24)
            updater = StrataUpdates(manager.path, manager)
            with patch.object(manager, "hardware", return_value=hardware), patch.object(
                updater, "registry_digest", side_effect=["sha256:" + "a" * 64, "sha256:" + "b" * 64]):
                updater._check()
            self.assertTrue(updater.status()["update_available"])
            row = {"engine": "strata", "container": "local-ai-example", "filename": "model.gguf",
                   "alias": "local-example", "context_tokens": 32768, "parallel_slots": 1,
                   "runtime": "gpu", "format": "gguf", "repo": "unsloth/Qwen3.6-35B-A3B-MTP-GGUF",
                   "hybrid_enabled": 1}
            old = manager.selected_strata_image(hardware)
            with updater.connect() as db:
                db.execute("INSERT INTO strata_update_jobs(id,started_at,status,stage) VALUES(?,?,?,?)",
                           ("test", "2026-12-02T00:00:00Z", "running", "queued"))
            calls = []
            def docker(method, path, *args):
                calls.append((method, path))
                return {"State": {"Running": True}} if method == "GET" else {}
            with patch.object(manager, "installed", return_value=[row]), patch.object(manager, "hardware", return_value=hardware), patch.object(manager, "_ensure_image"), \
                 patch.object(updater, "_wait_ready"), patch.object(updater, "check_async"), \
                 patch("engine_updates.docker_api", side_effect=docker):
                updater._update("test", hardware, old, latest)
            self.assertEqual(updater.status()["job"]["status"], "completed", updater.status()["job"])
            self.assertEqual(manager.selected_strata_image(hardware), latest)
            self.assertTrue(any(path.endswith("/stop?t=120") for _, path in calls))
            self.assertTrue(any(path.startswith("/containers/create?name=local-ai-example") for _, path in calls))

    def test_strata_failed_readiness_restores_previous_container(self):
        hardware = {"gpu": "RTX 3090", "gpu_provider": "nvidia", "driver_version": "580.178.04"}
        latest = "ghcr.io/niko1221/strata@sha256:" + "b" * 64
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "MODEL_DIR": folder, "MODEL_HOST_DIR": folder, "MODEL_NETWORK": "local-ai_ai_internal"}):
            manager = ModelManager(folder + "/benchmarks.db", "x" * 24)
            updater = StrataUpdates(manager.path, manager)
            row = {"engine": "strata", "container": "local-ai-example", "filename": "model.gguf",
                   "alias": "local-example", "context_tokens": 32768, "parallel_slots": 1,
                   "runtime": "gpu", "format": "gguf", "repo": "unsloth/Qwen3.6-35B-A3B-MTP-GGUF",
                   "hybrid_enabled": 1}
            old = manager.selected_strata_image(hardware)
            with updater.connect() as db:
                db.execute("INSERT INTO strata_update_jobs(id,started_at,status,stage) VALUES(?,?,?,?)",
                           ("test", "2026-12-02T00:00:00Z", "running", "queued"))
            calls = []
            def docker(method, path, *args):
                calls.append((method, path))
                return {"State": {"Running": True}} if method == "GET" else {}
            with patch.object(manager, "installed", return_value=[row]), patch.object(manager, "hardware", return_value=hardware), patch.object(manager, "_ensure_image"), \
                 patch.object(updater, "_wait_ready", side_effect=RuntimeError("failed health check")), \
                 patch.object(updater, "check_async"), patch("engine_updates.docker_api", side_effect=docker):
                updater._update("test", hardware, old, latest)
            self.assertEqual(manager.selected_strata_image(hardware), old)
            self.assertEqual(updater.status()["job"]["status"], "failed")
            self.assertTrue(any("/rename?name=local-ai-example" in path for _, path in calls))

    def test_interrupted_strata_update_restores_container_and_image_choice(self):
        hardware = {"gpu": "RTX 3090", "gpu_provider": "nvidia", "driver_version": "580.178.04"}
        new = "ghcr.io/niko1221/strata@sha256:" + "b" * 64
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "MODEL_DIR": folder, "MODEL_HOST_DIR": folder, "MODEL_NETWORK": "local-ai_ai_internal"}):
            manager = ModelManager(folder + "/benchmarks.db", "x" * 24)
            updater = StrataUpdates(manager.path, manager)
            old = manager.selected_strata_image(hardware)
            manager.save_strata_image(hardware, new)
            with updater.connect() as db:
                db.execute("INSERT INTO strata_update_jobs(id,started_at,status,stage,old_image,new_image,"
                           "model_name,backup_name,flavor,was_running) VALUES(?,?,?,?,?,?,?,?,?,?)",
                           ("interrupted", "2026-12-02T00:00:00Z", "running", "checking readiness", old, new,
                            "local-ai-example", "local-ai-example-strata-update", "cuda13", 1))
            calls = []
            def docker(method, path, *args):
                calls.append((method, path))
                return {"State": {"Running": True}} if method == "GET" else {}
            with patch("engine_updates.docker_api", side_effect=docker):
                recovered = StrataUpdates(manager.path, manager)
            self.assertEqual(recovered.status()["job"]["status"], "interrupted")
            self.assertEqual(manager.selected_strata_image(hardware), old)
            self.assertTrue(any("/rename?name=local-ai-example" in path for _, path in calls))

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
