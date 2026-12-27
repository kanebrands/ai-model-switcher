import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchmark_views import engine_label
from catalog_discovery import CatalogDiscovery
from engine_runtime import GUFO_IMAGE, GUFO_MODELS, gufo_devices, parse_prometheus
from hybrid_memory import memory_plan
from model_catalog import ModelManager
from model_views import compatible_engines, selectable_engines, specific_search_section


class GufoTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        with patch.dict(os.environ, MODEL_DIR=tmp.name, MODEL_HOST_DIR="/models", MODEL_NETWORK="internal"):
            self.manager = ModelManager(tmp.name + "/db", "test")
        self.device = "/dev/dri/renderD129"
        self.hw = dict(architecture="x86_64", gpu_provider="amd", ram_gib=64, disk_free_gib=500,
                       render_devices=[self.device], gufo_devices={self.device: "gfx1151"})
        self.repo = "unsloth/Qwen4-35B-A3B-GGUF"
        self.file = "UD-Q4_K_XL/" + GUFO_MODELS[self.repo][0]
        self.row = dict(repo=self.repo, filename="hf-example/" + self.file, format="gguf-sharded",
                        candidate_id="example", alias="local-example", engine="llama_cpp", container="example",
                        context_tokens=16384, runtime="vulkan", parallel_slots=2, hybrid_enabled=True, cpu_offload_gb=0)

    def test_kfd_detection_requires_matching_gpu_and_render_node(self):
        for i, version in enumerate([110500, 110501, 110502, 120001, 110501]):
            d = self.root / "class/kfd/kfd/topology/nodes" / str(i)
            d.mkdir(parents=True)
            (d/"properties").write_text(f"gfx_target_version {version}\ndrm_render_minor {128+i}\n")
        detected = gufo_devices([f"/dev/dri/renderD{i}" for i in range(128, 132)], self.root)
        self.assertEqual(detected, {"/dev/dri/renderD128": "gfx1150", self.device: "gfx1151"})
        self.assertNotIn("gufo", selectable_engines(self.row, dict(self.hw, gufo_devices={})))
        self.assertNotIn("gufo", selectable_engines(self.row, dict(self.hw, architecture="arm64")))
        self.assertNotIn("gufo", selectable_engines(self.row, dict(self.hw, render_devices=[])))
        self.assertFalse(memory_plan(dict(self.hw, vram_mib=32768), 62*2**30)["fits"])

    def test_approved_variants_and_container(self):
        for repo, names in GUFO_MODELS.items():
            for name in names:
                fmt = "gguf-sharded" if "-of-" in name else "gguf"
                row = dict(self.row, repo=repo, filename=name, format=fmt)
                self.assertIn("gufo", selectable_engines(row, self.hw))
                self.assertIn("Gufo (installed)", compatible_engines(row, self.hw, [GUFO_IMAGE]))
        self.assertNotIn("gufo", selectable_engines(dict(self.row, repo="unknown/model"), self.hw))
        with self.assertRaises(ValueError):
            self.manager.serving_config("../" + self.file, "local-test", 4096, engine="gufo",
                                        model_format="gguf-sharded", repo=self.repo, hardware=self.hw)
        with patch.object(self.manager, "installed", return_value=[self.row]), \
             patch.object(self.manager, "hardware", return_value=self.hw), \
             patch.object(self.manager, "_ensure_image") as pull, \
             patch("model_catalog.docker_api", return_value={"State":{"Running":False}}) as api:
            change = self.manager.prepare_engine_change("hf-example","gufo")
            pull.assert_called_once_with(GUFO_IMAGE)
            config = api.call_args.args[2]
            self.assertEqual(config["Image"], GUFO_IMAGE)
            self.assertIn("--no-download", config["Cmd"])
            self.assertIn("local-example", config["Cmd"])
            self.assertEqual(config["Cmd"][config["Cmd"].index("--sessions")+1], "2")
            host = config["HostConfig"]
            self.assertEqual(host["Binds"], ["/models/hf-example/UD-Q4_K_XL:/weights:ro"])
            self.assertEqual([x["PathOnHost"] for x in host["Devices"]], ["/dev/kfd", self.device])
            self.assertEqual(host["NetworkMode"],"internal")
            self.assertNotIn("PortBindings", host)
            self.manager.finish_engine_change(change, False)
            self.assertIn("/rename?name=example", api.call_args.args[1])

    def test_discovery_and_incomplete_shards(self):
        discovery = CatalogDiscovery(self.manager.path, self.manager)
        files = [{"rfilename": x, "size": 500000000, "lfs":{"sha256":"a"*64}}
                 for x in (self.file, self.file.replace("00001","00002"), "unrelated.gguf")]
        def fetch(url):
            return {"sha":"a"*40, "siblings":files if self.repo in url else []}
        with patch.object(self.manager, "hardware", return_value=self.hw), patch("catalog_discovery.fetch_json", fetch):
            for i, query in enumerate(("", "unsloth qwen4", "inkling", "")):
                if i == 3:
                    files.pop(1)
                with discovery.connect() as db:
                    db.execute("INSERT INTO model_searches(id,started_at,query,status,engine) VALUES(?,?,?,'running','gufo')",
                               (str(i),str(i),query))
                discovery._search(str(i),query,"gufo")
                search = discovery.latest_search()
                self.assertEqual(search["status"], "completed")
                self.assertEqual(len(search["items"]), int(i < 2))
                if i == 0:
                    self.assertEqual(discovery.candidate(search["items"][0]["id"])["preferred_engine"], "gufo")
                    self.assertIn('value="gufo" selected', specific_search_section(search, [], [], "token", hardware=self.hw))

    def test_metrics_and_benchmark_identity(self):
        raw = 'gufo_slot_generated_tokens_total{slot="0"} 5\ngufo_slot_generated_tokens_total{slot="1"} 8\ngufo_device_lost_total NaN'
        result = parse_prometheus(raw, "gufo")
        self.assertEqual(result["gufo_slot_generated_tokens_total"]["value"], 13)
        self.assertNotIn("gufo_device_lost_total", result)
        self.assertEqual(engine_label({"system_json":json.dumps({"engine":"gufo"})}), "Gufo")

    def test_install_from_gufo_search_keeps_engine_and_file(self):
        import hashlib
        from benchmarks import MODELS
        repo = "unsloth/Inkling-2-Mini-GGUF"
        name = GUFO_MODELS[repo][0]
        key = "discovered-" + "a"*16
        candidate = dict(id=key, name="Inkling", file=name, repo=repo, preferred_engine="gufo", format="gguf")
        metadata = dict(format="gguf", size=4, sha256=hashlib.sha256(b"GGUF").hexdigest(), revision="b"*40)
        folder = self.root / ".catalog_downloads" / key
        folder.mkdir(parents=True)
        (folder / name).write_bytes(b"GGUF")
        with self.manager.connect() as db:
            db.execute("INSERT INTO model_jobs(id,candidate_id,started_at,status,stage) VALUES('test',?,'now','queued','queued')", (key,))
        def docker(method, path, *args):
            if method == "GET":
                return {"State":{"Running":False,"ExitCode":0}}
            return {"Id":"container"}
        self.addCleanup(MODELS.pop, "hf-"+key, None)
        with patch("model_catalog.docker_api", side_effect=docker) as api, patch.object(self.manager, "_ensure_image") as pull:
            self.manager._install("test", candidate, metadata, 8192, "vulkan", self.hw)
            with self.manager.connect() as db:
                row = db.execute("SELECT * FROM model_jobs WHERE id='test'").fetchone()
            self.assertEqual(row["status"], "completed", row["error"])
            pull.assert_called_once_with(GUFO_IMAGE)
            installed = self.manager.installed()[0]
            self.assertEqual(installed["engine"], "gufo")
            self.assertIn("gufo", selectable_engines(installed, self.hw))
            config = next(call.args[2] for call in api.call_args_list if len(call.args)>2 and call.args[2].get("Image")==GUFO_IMAGE)
            self.assertEqual(config["HostConfig"]["Binds"], ["/models/"+key+"--"+name+":/weights/"+key+"--"+name+":ro"])

    def test_any_engine_prioritizes_gufo_before_repository_and_variant_limits(self):
        discovery = CatalogDiscovery(self.manager.path, self.manager)
        repo = "unsloth/Qwen3.8-27B-GGUF"
        files = [{"rfilename": name, "size": 500000000, "lfs": {"sha256": "a"*64}}
                 for name in ("other-Q2.gguf", "other-Q3.gguf", *GUFO_MODELS[repo])]
        def fetch(url):
            if "?search=" in url:
                return [{"id": f"publisher/model-{i}"} for i in range(23)] + [{"id": repo}]
            return {"sha":"b"*40, "siblings":files if repo in url else []}
        with discovery.connect() as db:
            db.execute("INSERT INTO model_searches(id,started_at,query,status,engine) VALUES('a','now','Qwen38','running','any')")
        with patch.object(self.manager, "hardware", return_value=self.hw), patch("catalog_discovery.fetch_json", fetch):
            discovery._search("a", "Qwen38", "any")
            search = discovery.latest_search()
            self.assertEqual([x["file"] for x in search["items"]], list(GUFO_MODELS[repo]))
            self.assertIsNone(discovery.candidate(search["items"][0]["id"])["preferred_engine"])
            page = specific_search_section(search, [], [], "test", hardware=self.hw, engine_images=[GUFO_IMAGE])
            self.assertIn("Gufo (installed)", page)

    def test_gufo_results_recheck_hardware_and_ignore_llama_build(self):
        from catalog_discovery import gufo_matches
        repo = "unsloth/Inkling-2-Mini-GGUF"
        name = GUFO_MODELS[repo][0]
        self.assertTrue(gufo_matches(repo, name, "inkling2 q4"))
        self.assertFalse(gufo_matches(repo, name, "another/Inkling-2-Mini-GGUF"))
        row = dict(id="test", repo=repo, file=name, format="gguf", size_gb=16, sha256="b"*64,
                   preferred_engine="gufo", runtime="gpu", min_engine_build=12600, fits=True)
        search = dict(items=[row], engine="gufo", status="completed")
        self.assertNotIn("disabled>Install", specific_search_section(search, [], [], "test", hardware=self.hw))
        page = specific_search_section(search, [], [], "test", hardware=dict(self.hw, gufo_devices={}))
        self.assertIn("disabled>Install", page)
        self.assertIn("Gufo requires", page)
