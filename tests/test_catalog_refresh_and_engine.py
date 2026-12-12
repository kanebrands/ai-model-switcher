import json
import os
import tempfile
import unittest
from unittest.mock import patch
import urllib.parse

from catalog_discovery import CatalogDiscovery, candidate_id, normalize_search, selected_gguf, verified_ggufs
from engine_updates import EngineUpdates
from model_catalog import ModelManager
from model_views import index


class CatalogRefreshTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"MODEL_DIR": self.temp.name,
                                        "MODEL_HOST_DIR": self.temp.name,
                                        "MODEL_NETWORK": "local-ai_ai_internal"})
        self.env.start()
        self.manager = ModelManager(self.temp.name + "/catalog.db", "test")
        self.discovery = CatalogDiscovery(self.manager.path, self.manager)

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def test_basalt_search_and_gpu_gate(self):
        from engine_runtime import basalt_blocker, drm_name, strata_image
        from model_views import selectable_engines, specific_search_section
        amd = dict(gpu_provider="amd", gpu=drm_name("amd", "0x7550"), render_devices=["/dev/dri/renderD128"],
                   vram_mib=16384, ram_gib=64, disk_free_gib=200)
        self.assertIn("rocm-gfx120x", strata_image(amd))
        hw = dict(amd, gpu_provider="nvidia", architecture="x86_64", compute_cap="12.0", avx2=True, driver_version="580.1")
        self.assertFalse(basalt_blocker(hw))
        self.assertTrue(basalt_blocker(dict(hw, compute_cap="8.6")))
        repo = "jesdga/Qwen4-35B-A3B-Basalt"
        files = [{"rfilename": name, "size": 10**10, "lfs": {"sha256": "a"*64}}
                 for name in ["Qwen4-NVFP4.basalt", "Qwen4.gguf", "other.basalt", "../bad.basalt"]]
        with self.discovery.connect() as db:
            db.execute("INSERT INTO model_searches(id,started_at,query,status,engine) VALUES(?,?,?,?,?)",
                       ("b", "2026", "nvfp4", "running", "basalt"))
        with patch.object(self.manager, "hardware", return_value=amd), patch("catalog_discovery.fetch_json",
                side_effect=[[{"id": repo}], {"sha": "b"*40, "siblings": files}]):
            self.discovery._search("b", "nvfp4", "basalt")
            search = self.discovery.latest_search()
            self.assertEqual([x["file"] for x in search["items"]], ["Qwen4-NVFP4.basalt"])
            item = self.discovery.candidate(search["items"][0]["id"])
            self.assertEqual(selectable_engines(item, amd), ())
            self.assertIn("disabled>Install", specific_search_section(search, [], [], "token", hardware=amd))
            self.assertEqual(selectable_engines(item, hw), ("basalt",))
            config = self.manager.serving_config(item["file"], "local-test", 8192, model_format="basalt",
                                                 engine="basalt", hardware=hw)
            env = dict(x.split("=", 1) for x in config["Env"])
            self.assertEqual(json.loads(env["BASALT_CONFIG"])["models"][0]["alias"], "local-test")

    def test_basalt_build_failure_reports_error_and_cleans_helper(self):
        from engine_updates import BasaltUpdates
        updater = BasaltUpdates()
        updater.latest = "v0.7.3"
        with patch("engine_updates.docker_api", side_effect=[{"Id":"helper"}, {}, {"State":{"Running":False,"ExitCode":1}}, b"", {}]) as docker:
            updater._run("update")
        self.assertIn("failed", updater.message)
        self.assertEqual(docker.call_args.args, ("DELETE", "/containers/helper?force=1"))
        self.assertFalse(updater.busy)

    def test_native_strata_pack_can_be_selected_from_search(self):
        repo = "strata-engine/Qwen4-35B-A3B-Strata"
        filename = "Qwen4-35B-A3B-Balanced.strata"
        candidate = {"id": candidate_id(repo, filename), "repo": repo, "file": filename,
                     "format": "strata-pack", "sha256": "a" * 64, "size": 34_156_426_224}
        with self.discovery.connect() as db:
            db.execute("INSERT INTO model_searches(id,started_at,query,status,engine,items_json) "
                       "VALUES(?,?,?,?,?,?)", ("qwen4", "2026-12-06T00:00:00Z", repo,
                                           "completed", "strata", json.dumps([candidate])))
        self.assertEqual(self.discovery.candidate(candidate["id"])["format"], "strata-pack")
        candidate["repo"] = "untrusted/Qwen4-35B-A3B-Strata"
        with self.discovery.connect() as db:
            db.execute("UPDATE model_searches SET items_json=? WHERE id='qwen4'", (json.dumps([candidate]),))
        self.assertIsNone(self.discovery.candidate(candidate["id"]))

    def test_selects_complete_verified_gguf_not_projector_or_shard(self):
        siblings = [
            {"rfilename": "model-Q4_K_M-00001-of-00002.gguf", "size": 9_000_000_000,
             "lfs": {"sha256": "a" * 64}},
            {"rfilename": "mmproj-Q4_K_M.gguf", "size": 1_000_000_000,
             "lfs": {"sha256": "b" * 64}},
            {"rfilename": "model-Q4_K_M.gguf", "size": 18_000_000_000,
             "lfs": {"sha256": "c" * 64}},
        ]
        self.assertEqual(selected_gguf(siblings)[2], "model-Q4_K_M.gguf")
        self.assertEqual(selected_gguf([{"rfilename": "large-Q4_K_M.gguf", "size": 42_000_000_000,
                                         "lfs": {"sha256": "d" * 64}}])[1], 42_000_000_000)

    def test_specific_search_accepts_any_publisher_and_quantization(self):
        repo = "another-publisher/Specific-Model-GGUF"
        self.assertEqual(normalize_search("https://huggingface.co/" + repo), repo)
        with self.assertRaises(ValueError):
            normalize_search("https://example.com/" + repo)
        info = {"sha": "a" * 40, "pipeline_tag": "text-generation", "siblings": [
            {"rfilename": "Specific-Q2_K.gguf", "size": 2_000_000_000, "lfs": {"sha256": "b" * 64}},
            {"rfilename": "Specific-Q8_0.gguf", "size": 6_000_000_000, "lfs": {"sha256": "c" * 64}},
            {"rfilename": "Specific-Q4_K_M-00001-of-00002.gguf", "size": 9_000_000_000,
             "lfs": {"sha256": "d" * 64}},
            {"rfilename": "mmproj-Specific.gguf", "size": 500_000_000, "lfs": {"sha256": "e" * 64}},
        ]}
        self.assertEqual(len(verified_ggufs(info["siblings"])), 2)
        with patch.object(self.manager, "hardware", return_value={"vram_mib": None, "ram_gib": 8, "disk_free_gib": 100}), \
             patch("catalog_discovery.fetch_json", return_value=info):
            with self.discovery.connect() as db:
                db.execute("INSERT INTO model_searches(id,started_at,query,status) VALUES(?,?,?,?)",
                           ("search", "2026-11-27T00:00:00+00:00", repo, "running"))
            self.discovery._search("search", repo)
        result = self.discovery.latest_search()
        self.assertEqual(result["status"], "completed")
        self.assertEqual([item["file"] for item in result["items"]], ["Specific-Q2_K.gguf", "Specific-Q8_0.gguf"])
        self.assertEqual([item["fits"] for item in result["items"]], [True, False])
        self.assertTrue(all(item["runtime"] == "cpu" for item in result["items"]))
        self.assertEqual(self.discovery.candidate(result["items"][0]["id"])["repo"], repo)

    def test_specific_search_form_warns_and_requires_override(self):
        hardware = {"gpu": None, "vram_mib": None, "ram_gib": 8, "disk_free_gib": 100}
        item = {"id": "discovered-" + "a" * 16, "repo": "other/large-GGUF", "file": "large-Q8_0.gguf",
                "sha256": "b" * 64, "size_gb": 20, "runtime": "cpu", "fits": False}
        page = index(hardware, [], [], [], "test", search={"status": "completed", "query": "large",
                                                     "items": [item], "error": None})
        self.assertIn('action="/models/search"', page)
        self.assertIn('name="override_fit" value="1" required', page)
        self.assertIn("Memory estimate exceeded", page)
        self.assertIn("other/large-GGUF", page)

    def test_engine_filter_search_input_and_strata_refinement(self):
        hardware = {"gpu": "NVIDIA RTX 3090", "gpu_provider": "nvidia", "driver_version": "580.1",
                    "vram_mib": 24576, "ram_gib": 128, "disk_free_gib": 100}
        repos = ["unsloth/Qwen3.6-35B-A3B-GGUF", "bartowski/Qwen3.6-35B-A3B-GGUF",
                 "ggml-org/Inkling-2-Mini-GGUF", "other/Unrelated-GGUF"]
        sha = "a" * 40
        digest = "b" * 64

        def fake_fetch(url):
            if "api/models?" in url:
                family = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["search"][0]
                return [{"id": repo} for repo in repos if family.lower() in repo.lower()]
            repo = url.split("/api/models/", 1)[1].split("/revision/", 1)[0]
            return {"sha": sha, "pipeline_tag": "text-generation", "siblings": [
                {"rfilename": "model-Q4_K_M.gguf", "size": 4_000_000_000,
                 "lfs": {"sha256": digest}}]}

        with patch.object(self.manager, "hardware", return_value=hardware), \
             patch("catalog_discovery.fetch_json", side_effect=fake_fetch):
            for run_id, query in (("broad", ""), ("publisher", "unsloth"), ("family", "Qwen")):
                with self.discovery.connect() as db:
                    db.execute("INSERT INTO model_searches(id,started_at,query,status,engine) VALUES(?,?,?,?,?)",
                               (run_id, "2026-11-27T00:00:00+00:00", query, "running", "strata"))
                self.discovery._search(run_id, query, "strata")
                with self.discovery.connect() as db:
                    row = db.execute("SELECT status,items_json FROM model_searches WHERE id=?", (run_id,)).fetchone()
                self.assertEqual(row["status"], "completed")
                found = [item["repo"] for item in json.loads(row["items_json"])]
                if run_id == "broad":
                    self.assertEqual(found, repos[:2])
                elif run_id == "publisher":
                    self.assertEqual(found, [repos[0]])
                else:
                    self.assertEqual(found, repos[:2])

        with patch("catalog_discovery.threading.Thread") as worker:
            run_id = self.discovery.start_search("", "strata")
            worker.assert_called_once()
            self.assertEqual(self.discovery.latest_search()["engine"], "strata")
        with self.assertRaises(ValueError):
            self.discovery.start_search("", "any")
        with self.assertRaises(ValueError):
            self.discovery.start_search("Qwen", "bad-engine")

    def test_search_result_pages_and_engine_selector(self):
        hardware = {"gpu": "NVIDIA RTX 3090", "gpu_provider": "nvidia", "driver_version": "580.1",
                    "vram_mib": 24576, "ram_gib": 128, "disk_free_gib": 100}
        items = [{"id": f"discovered-{n:016d}", "repo": f"owner/Qwen-{n}-GGUF",
                  "file": "model-Q4_K_M.gguf", "files": ["model-Q4_K_M.gguf"],
                  "sha256": "b" * 64, "size": 4_000_000_000, "size_gb": 4,
                  "format": "gguf", "runtime": "gpu", "fits": True} for n in range(30)]
        page = index(hardware, [], [], [], "test", search={"status": "completed", "query": "Qwen",
                       "engine": "strata", "items": items, "error": None}, search_page=2)
        self.assertIn('<option value="strata" selected>Strata</option>', page)
        self.assertIn('search_page=1', page)
        self.assertIn('page 2 of 2', page)
        self.assertIn('owner/Qwen-29-GGUF', page)
        self.assertNotIn('owner/Qwen-0-GGUF', page)

    def test_keyword_search_reaches_non_curated_publisher_and_blocks_low_disk(self):
        repo = "independent/Example-GGUF"
        summary = {"id": repo, "pipeline_tag": "text-generation"}
        info = {"sha": "a" * 40, "siblings": [{"rfilename": "Example-Q6_K.gguf",
                 "size": 4_000_000_000, "lfs": {"sha256": "b" * 64}}]}
        hardware = {"vram_mib": 24576, "ram_gib": 64, "disk_free_gib": 1}
        with patch.object(self.manager, "hardware", return_value=hardware), \
             patch("catalog_discovery.fetch_json", side_effect=lambda url: [summary] if "api/models?" in url else info):
            with self.discovery.connect() as db:
                db.execute("INSERT INTO model_searches(id,started_at,query,status) VALUES(?,?,?,?)",
                           ("keyword", "2026-11-27T00:00:00+00:00", "Example", "running"))
            self.discovery._search("keyword", "Example")
        item = self.discovery.latest_search()["items"][0]
        self.assertEqual(item["repo"], repo)
        self.assertEqual(item["runtime"], "gpu")
        self.assertFalse(item["disk_fits"])
        page = index({"gpu": "GPU", **hardware}, [], [], [], "test", search=self.discovery.latest_search())
        self.assertIn("Insufficient disk", page)
        self.assertIn('type="submit" disabled', page)

    def test_search_stores_inkling_with_engine_requirement(self):
        repo = "bartowski/Inkling-2-Mini-GGUF"
        summary = {"id": repo, "createdAt": "2026-11-20T00:00:00Z",
                   "pipeline_tag": "text-generation"}
        info = {"sha": "a" * 40, "siblings": [{"rfilename": "Inkling-2-Mini-Q4_K_M.gguf",
                 "size": 18_660_000_000, "lfs": {"sha256": "b" * 64}}]}
        hardware = {"vram_mib": 24576, "disk_free_gib": 100}
        with patch.object(self.manager, "hardware", return_value=hardware), \
             patch("catalog_discovery.fetch_json", side_effect=lambda url: [summary] if "api/models?" in url else info):
            with self.discovery.connect() as db:
                db.execute("INSERT INTO catalog_refreshes(id,started_at,query,status) VALUES(?,?,?,?)",
                           ("run", "2026-11-26T00:00:00+00:00", "Inkling", "running"))
            self.discovery._refresh("run", "Inkling")
        latest = self.discovery.latest()
        self.assertEqual(latest["status"], "completed")
        self.assertEqual(len(latest["items"]), 1)
        self.assertEqual(latest["items"][0]["min_engine_build"], 12600)
        self.assertEqual(latest["items"][0]["id"], candidate_id(repo, "Inkling-2-Mini-Q4_K_M.gguf"))

    def test_discovered_install_requires_engine_and_ui_disables_button(self):
        candidate = {"id": "discovered-" + "a" * 16, "repo": "bartowski/Inkling-2-Mini-GGUF",
                     "file": "Inkling-Q4_K_M.gguf", "min_engine_build": 12600}
        with patch.object(self.manager, "hardware", return_value={"gpu": "3090", "vram_mib": 24576,
                                                                "ram_gib": 125, "disk_free_gib": 100}), \
             patch.object(self.manager, "_metadata", return_value={"revision": "a" * 40,
                                                                   "size": 18_660_000_000, "sha256": "b" * 64}):
            with self.assertRaisesRegex(ValueError, "requires llama.cpp build"):
                self.manager.start_install(candidate["id"], candidate, 12033)
        hardware = {"gpu": "3090", "vram_mib": 24576, "ram_gib": 125, "disk_free_gib": 100}
        page = index(hardware, [], [], [], "test", discovery={"status": "completed", "query": "Inkling",
                     "items": [{**candidate, "name": "Inkling", "created_at": "2026-11-20",
                                "size_gb": 18.7, "pipeline": "text-generation", "ablit": False,
                                "installed": False}]}, engine={"local_build": 12033})
        self.assertIn("Needs llama.cpp build 12600+", page)
        self.assertIn('action="/models/engine/check"', page)
        self.assertIn('action="/models/refresh"', page)
        self.assertIn('action="/models/hardware/rescan"', page)

    def test_hardware_change_requests_new_discovery(self):
        with self.discovery.connect() as db:
            db.execute("INSERT INTO catalog_refreshes(id,started_at,query,status,hardware_fingerprint) "
                       "VALUES(?,?,?,?,?)", ("old", "2026-11-26T00:00:00+00:00", "", "completed", "old-gpu"))
        hardware = {"fingerprint": "new-gpu", "vram_mib": 32768, "disk_free_gib": 100}
        with patch.object(self.discovery, "start_refresh") as start:
            self.discovery.maybe_refresh(hardware)
        start.assert_called_once_with("", hardware)

    def test_probe_gpu_when_no_model_is_running(self):
        def fake_docker(method, path, body=None):
            if path == "/info":
                return {"MemTotal": 128 * 2**30, "NCPU": 24}
            if method == "POST" and path.startswith("/containers/create?"):
                return {"Id": "probe"}
            if path == "/containers/probe/json":
                return {"State": {"Running": False}}
            if path.startswith("/containers/probe/logs?"):
                return b"logs"
            if method == "GET" and path.startswith("/containers/"):
                return {"State": {"Running": False}}
            return b""
        with patch("model_catalog.docker_api", side_effect=fake_docker), \
             patch("model_catalog.docker_stream_text", return_value="NVIDIA RTX 5090, 32768, GPU-new"):
            first = self.manager.hardware(force=True)
            second = self.manager.hardware()
        self.assertEqual(first["gpu"], "NVIDIA RTX 5090")
        self.assertEqual(first["vram_mib"], 32768)
        self.assertEqual(first["cpu_threads"], 24)
        self.assertEqual(first["fingerprint"], second["fingerprint"])


class EngineCheckTests(unittest.TestCase):
    def test_detects_new_image_by_registry_manifest_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            updates = EngineUpdates(directory + "/engine.db", "test")
            with patch.object(updates, "local_image_id", return_value="sha256:" + "a" * 64), \
                 patch.object(updates, "local_registry_digest", return_value="sha256:" + "a" * 64), \
                 patch("engine_updates.ghcr_tag_digest", return_value="sha256:" + "b" * 64), \
                 patch.object(updates, "local_build", return_value=12033):
                updates._check()
            self.assertTrue(updates.status()["update_available"])
            self.assertEqual(updates.status()["local_build"], 12033)

    def test_current_manifest_is_not_offered_as_an_update(self):
        with tempfile.TemporaryDirectory() as directory:
            updates = EngineUpdates(directory + "/engine.db", "test")
            with patch.object(updates, "local_image_id", return_value="sha256:" + "a" * 64), \
                 patch.object(updates, "local_registry_digest", return_value="sha256:" + "b" * 64), \
                 patch("engine_updates.ghcr_tag_digest", return_value="sha256:" + "b" * 64), \
                 patch.object(updates, "local_build", return_value=12767):
                updates._check()
            self.assertFalse(updates.status()["update_available"])


if __name__ == "__main__":
    unittest.main()
