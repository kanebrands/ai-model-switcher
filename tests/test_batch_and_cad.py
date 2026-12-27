import re
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

import benchmark_views
import model_views
import multimodal_profiles as profiles
from engine_updates import IMAGE, UpdateAll
from vllm_updates import GPU_COMPOSE_IMAGE


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.engines = [Mock(busy=False, checking=False, error=None) for _ in range(4)]
        for engine in self.engines:
            engine.status.return_value = dict(update_available=True, job=dict(id="a", status="completed"))
            engine.start_update.return_value = "a"
        self.batch = UpdateAll(*self.engines)
        self.hw = dict(gpu_provider="nvidia", gpu="Example", vram_mib=24000, ram_gib=64, disk_free_gib=90,
                       compute_cap="12.0", architecture="amd64", avx2=True, driver_version="580")
        self.images = {IMAGE, "strata-selected", GPU_COMPOSE_IMAGE, "local-ai/basalt:current", "basalt-version:v1"}

    def results(self):
        end = time.monotonic() + 5
        while self.batch.busy and time.monotonic() < end:
            time.sleep(.01)
        self.assertFalse(self.batch.busy)
        return self.batch.status()["results"]

    def test_parallel_and_partial_failure(self):
        barrier = threading.Barrier(2, timeout=2)
        for engine in self.engines[:2]:
            engine.start_update.side_effect = lambda: (barrier.wait(), "a")[1]
        self.engines[1].status.return_value["job"] = dict(id="a", status="failed", error="disk full")
        self.engines[2].status.return_value = dict(update_available=False)
        self.engines[3].status.return_value = dict(latest="v2")
        self.batch.start(self.hw, self.images)
        self.assertEqual(self.results(), {"llama.cpp": "Updated", "Strata": "Failed · disk full",
                                         "vLLM": "Current", "Basalt": "Updated"})
        self.engines[2].start_update.assert_not_called()
        self.engines[3].start.assert_called_with(self.hw, "update")

    def test_absent_images_and_incompatible_hardware(self):
        self.batch.start({}, self.images - {"strata-selected"})
        self.assertTrue(all(s.startswith("Skipped") for s in self.results().values()))
        for engine in self.engines:
            engine.start_update.assert_not_called()
            engine.start.assert_not_called()

    def test_busy_ui_and_check_failure(self):
        engine = self.engines[0]
        engine.checking = True
        engine.status.return_value = dict(error="<offline>")
        self.batch.start(self.hw, {IMAGE})
        try:
            with self.assertRaises(RuntimeError):
                self.batch.start(self.hw, self.images)
            page = model_views.index(self.hw, [], [], [], "test", batch=self.batch.status())
            self.assertIn('action="/models/engines/update"', page)
            self.assertIn('disabled>Update All', page)
            self.assertIn('data-operation-monitor=', page)
        finally:
            engine.checking = False
        self.assertIn("Failed", self.results()["llama.cpp"])
        engine.start_update.assert_not_called()
        self.assertIn("&lt;offline&gt;", model_views.engine_progress({}, {}, {}, {}, self.batch.status()))


class CadTests(unittest.TestCase):
    def setUp(self):
        self.hardware = dict(gpu="", ram_gib=32, disk_free_gib=90)
        self.rows = profiles.profile_rows(profiles.recommend(self.hardware, ["cpu", "coder"], False, False),
                                          {"saved": {"cad": {"text_mode": "coder"}}})
        self.cad = next(row for row in self.rows if row["id"] == "cad")
        self.snapshot = dict(state="ready", mode="coder", api_id="local-coder")

    def test_selected_model_download(self):
        self.assertTrue(self.cad["available"])
        page = profiles.page(self.rows, self.cad, self.hardware, "csrf")
        self.assertIn('formaction="/profiles/cad"', page)
        self.assertIn('aria-label="CAD model"', page)
        chat = Mock(return_value=({"choices": [{"message": {"content": "```scad\ncube(12);\n```"}}]}, 1))
        self.assertEqual(profiles.cad_source(self.cad, "cad", "coder", "box", self.snapshot, chat), b"cube(12);\n")
        self.assertEqual(chat.call_args.args[:2], ("coder", "local-coder"))

    def test_reject_stale_choice_or_invalid_source(self):
        chat = Mock()
        with self.assertRaises(RuntimeError):
            profiles.cad_source(self.cad, "cad", "cpu", "cube", self.snapshot, chat)
        chat.assert_not_called()
        for source in ("Just prose", "include <other.scad> cube(12);"):
            chat.return_value = ({"choices": [{"message": {"content": source}}]}, 1)
            with self.assertRaises(ValueError):
                profiles.cad_source(self.cad, "cad", "coder", "cube", self.snapshot, chat)

    def test_navigation_order(self):
        server = (Path(__file__).resolve().parents[1] / "server.py").read_text()
        self.assertIn("<main>{benchmark_views.MAIN_NAV}", server)
        for page in (profiles.page(self.rows, self.cad, self.hardware, "csrf"),
                     model_views.index(dict(self.hardware, vram_mib=0), [], [], [], "csrf"),
                     benchmark_views.shell("Model benchmarks", "")):
            nav = re.search(r'<nav aria-label="Main navigation">(.*?)</nav>', page).group(1)
            self.assertEqual(re.findall(r'href="([^"]+)"', nav),
                             ["/", "/models", "/benchmarks", "/profiles", "/image-edit", "/sharing", "/harnesses"])
