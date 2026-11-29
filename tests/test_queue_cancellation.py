"""Cancellation releases queued reservations and never publishes cancelled results."""
import os
import json
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import patch

from civitai_catalog import CivitaiCatalog
from benchmarks import docker_api
from media_catalog import MediaManager
from model_catalog import ModelManager
from multimodal_jobs import JobStore, PrivateJobStore, CPU_KINDS
from multimodal_profiles import live_queue_card, recent_jobs, page


class QueueCancellationTests(unittest.TestCase):
    def test_task_queue_and_running_result_are_cancelled(self):
        with tempfile.TemporaryDirectory() as folder:
            store = JobStore(Path(folder) / "jobs.db", Path(folder) / "artifacts")
            queued = store.submit("owner", "pdf", {}, b"%PDF-data")
            self.assertEqual(store.cancel(queued["id"])["status"], "cancelled")
            self.assertFalse((Path(folder) / "artifacts" / (queued["id"] + ".input")).exists())
            self.assertIsNone(store.claim(CPU_KINDS))
            running = store.submit("owner", "speech", {"text": "hello"})
            store.claim(CPU_KINDS)
            self.assertEqual(store.cancel(running["id"])["status"], "cancel_requested")
            store.complete(running["id"], {"text": "too late"}, b"audio", "audio/wav")
            self.assertEqual(store.get(running["id"])["status"], "cancelled")
            self.assertFalse((Path(folder) / "artifacts" / (running["id"] + ".result")).exists())

    def test_private_cancellation_erases_payload(self):
        store = PrivateJobStore()
        job = store.submit("owner", "ocr", {}, b"private image")
        store.claim(CPU_KINDS)
        store.cancel(job["id"])
        store.complete(job["id"], {"text": "private"})
        row = store.get(job["id"])
        self.assertEqual(row["status"], "cancelled")
        self.assertEqual(row["payload"], b"")
        self.assertIsNone(row["result"])

    def test_download_managers_cancel_pending_and_release_storage(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
                "MODEL_DIR": folder, "MODEL_HOST_DIR": folder, "MODEL_NETWORK": "test",
                "MEDIA_MODEL_DIR": folder, "MEDIA_HOST_DIR": folder}):
            db = str(Path(folder) / "jobs.db")
            language = ModelManager(db, "key")
            media = MediaManager(db)
            civitai = CivitaiCatalog(db, Path(folder), Path(folder) / "token")
            lang_id, media_id, civitai_id = (str(uuid.uuid4()) for _ in range(3))
            with language.connect() as conn:
                conn.execute("INSERT INTO model_jobs(id,candidate_id,started_at,status,stage) VALUES(?,?,?,?,?)",
                             (lang_id, "one", "today", "queued", "waiting"))
                conn.execute("INSERT INTO media_jobs(id,candidate_id,started_at,status,stage) VALUES(?,?,?,?,?)",
                             (media_id, "two", "today", "queued", "waiting"))
                conn.execute("INSERT INTO civitai_jobs VALUES(?,?,?,?,?,?,?,?)",
                             (civitai_id, "three", "image", "queued", "waiting", "today", None, None))
            language.pending_installs = [(lang_id, {}, {"size": 1000})]
            language.reserved_bytes = 1200
            media.pending_installs = [(media_id, [], 500)]
            media.reserved_bytes = 500
            civitai.pending = [(civitai_id, {"id": "three"})]
            self.assertEqual(language.cancel_install(lang_id), "cancelled")
            self.assertEqual(media.cancel_install(media_id), "cancelled")
            self.assertEqual(civitai.cancel_install(civitai_id), "cancelled")
            self.assertEqual(language.reserved_bytes, 0)
            self.assertEqual(media.reserved_bytes, 0)
            self.assertFalse(civitai.pending)
            with language.connect() as conn:
                for table, ident in (("model_jobs", lang_id), ("media_jobs", media_id),
                                     ("civitai_jobs", civitai_id)):
                    self.assertEqual(conn.execute(f"SELECT status FROM {table} WHERE id=?", (ident,)).fetchone()[0], "cancelled")

    def test_running_download_requests_stop_and_card_has_cancel(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
                "MODEL_DIR": folder, "MODEL_HOST_DIR": folder, "MODEL_NETWORK": "test"}):
            manager = ModelManager(str(Path(folder) / "jobs.db"), "key")
            ident = str(uuid.uuid4())
            with manager.connect() as db:
                db.execute("INSERT INTO model_jobs(id,candidate_id,started_at,status,stage) VALUES(?,?,?,?,?)",
                           (ident, "one", "today", "running", "downloading"))
            with patch("model_catalog.docker_api") as docker:
                self.assertEqual(manager.cancel_install(ident), "cancel_requested")
            docker.assert_called_once()
            with self.assertRaises(Exception):
                manager._check_download(ident)
            card = live_queue_card([{"id": ident, "source": "language", "name": "one",
                                     "created_at": "today", "status": "running", "stage": "downloading",
                                     "position": None}], "token")
            self.assertIn('action="/profiles/cancel"', card)
            self.assertIn('data-live-queue', card)

    def test_restart_finishes_cancellation_and_cleans_partial_files(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
                "MODEL_DIR": folder, "MODEL_HOST_DIR": folder, "MODEL_NETWORK": "test",
                "MEDIA_MODEL_DIR": folder, "MEDIA_HOST_DIR": folder}):
            db = str(Path(folder) / "jobs.db")
            language = ModelManager(db, "key")
            media = MediaManager(db)
            civitai = CivitaiCatalog(db, Path(folder), Path(folder) / "token")
            ids = [str(uuid.uuid4()) for _ in range(3)]
            with language.connect() as conn:
                conn.execute("INSERT INTO model_jobs(id,candidate_id,started_at,status,stage) VALUES(?,?,?,?,?)",
                             (ids[0], "one", "today", "cancel_requested", "downloading"))
                conn.execute("INSERT INTO media_jobs(id,candidate_id,started_at,status,stage) VALUES(?,?,?,?,?)",
                             (ids[1], "two", "today", "cancel_requested", "downloading"))
                conn.execute("INSERT INTO civitai_jobs VALUES(?,?,?,?,?,?,?,?)",
                             (ids[2], "three", "image", "cancel_requested", "downloading", "today", None, None))
            partials = [Path(folder) / ".catalog_downloads/one/partial.gguf",
                        Path(folder) / ".media_downloads" / ids[1] / "repo/partial.safetensors",
                        Path(folder) / (".partial." + ids[2] + ".part")]
            for path in partials:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"partial")
            with patch("model_catalog.docker_api"), patch("media_catalog.docker_api"):
                ModelManager(db, "key")
                MediaManager(db)
            CivitaiCatalog(db, Path(folder), Path(folder) / "token")
            self.assertTrue(all(not path.exists() for path in partials))
            with language.connect() as conn:
                for table, ident in (("model_jobs", ids[0]), ("media_jobs", ids[1]),
                                     ("civitai_jobs", ids[2])):
                    self.assertEqual(conn.execute(f"SELECT status FROM {table} WHERE id=?", (ident,)).fetchone()[0], "cancelled")

    def test_recent_history_combines_sources_and_explains_failure(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
                "MODEL_DIR": folder, "MODEL_HOST_DIR": folder, "MODEL_NETWORK": "test",
                "MEDIA_MODEL_DIR": folder, "MEDIA_HOST_DIR": folder}):
            db_path = str(Path(folder) / "catalog.db")
            task_path = str(Path(folder) / "tasks.db")
            task_store = JobStore(task_path, Path(folder) / "artifacts")
            task_store.submit("owner", "ocr", {}, b"image")
            manager = ModelManager(db_path, "key")
            MediaManager(db_path)
            CivitaiCatalog(db_path, Path(folder), Path(folder) / "token")
            with manager.connect() as db:
                db.execute("INSERT INTO model_jobs(id,candidate_id,started_at,status,stage,error) VALUES(?,?,?,?,?,?)",
                           (str(uuid.uuid4()), "qwen3-06b-planner", "2026-11-29T00:00:00+00:00",
                            "completed", "installed", None))
                db.execute("INSERT INTO media_jobs(id,candidate_id,started_at,status,stage,error) VALUES(?,?,?,?,?,?)",
                           (str(uuid.uuid4()), "sdxl-base", "2026-11-29T00:01:00+00:00",
                            "failed", "failed", "Docker API 400: invalid mount"))
                db.execute("INSERT INTO civitai_jobs VALUES(?,?,?,?,?,?,?,?)",
                           (str(uuid.uuid4()), "civitai-1-2", "image", "failed", "failed",
                            "2026-11-29T00:02:00+00:00", "2026-11-29T00:03:00+00:00", "HTTPError: HTTP Error 401"))
                item = {"id": "civitai-1-2", "name": "Example", "file": "example.safetensors",
                        "source_url": "https://civitai.com/models/1?modelVersionId=2",
                        "download_url": "https://civitai.com/api/download/models/2"}
                db.execute("INSERT INTO civitai_searches VALUES(?,?,?,?,?,?)",
                           (str(uuid.uuid4()), "image", "example", "today", json.dumps([item]), None))
            jobs = recent_jobs(task_path, db_path)
            self.assertEqual({job["source"] for job in jobs},
                             {"Task", "Hugging Face · language", "Hugging Face · media", "Civitai"})
            self.assertEqual(next(job["name"] for job in jobs if job["source"] == "Civitai"), "Example")
            rendered = page([], None, {"gpu": "CPU only", "ram_gib": 16}, "csrf", jobs=jobs)
            self.assertIn("HTTPError: HTTP Error 401", rendered)
            self.assertIn("https://civitai.com/api/download/models/2", rendered)
            self.assertIn("Docker API 400: invalid mount", rendered)
            self.assertIn("<summary>Failed</summary>", rendered)

    def test_docker_error_records_detail_without_api_key(self):
        class Response:
            status = 400
            def read(self):
                return b'{"message":"invalid mount using secret-example"}'
        with patch.dict(os.environ, {"BENCHMARK_API_KEY": "secret-example"}), \
             patch("benchmarks.http.client.HTTPConnection") as connection, \
             patch("benchmarks.socket.socket"):
            connection.return_value.getresponse.return_value = Response()
            with self.assertRaisesRegex(RuntimeError, "Docker API 400: invalid mount using \\[redacted\\]"):
                docker_api("GET", "/test")


if __name__ == "__main__":
    unittest.main()
