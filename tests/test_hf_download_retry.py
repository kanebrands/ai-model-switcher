"""Exercise the real downloader against an interrupted HTTP transfer."""
import http.server
import json
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from model_catalog import DOWNLOAD_SCRIPT, download_exit_error


class InterruptedDownloadTests(unittest.TestCase):
    def test_container_memory_kill_is_reported_with_exit_code(self):
        message = download_exit_error({"ExitCode": 137, "OOMKilled": True})
        self.assertIn("code 137", message)
        self.assertIn("out of memory", message)

    def test_resumes_partial_file_and_skips_completed_file(self):
        content = bytes(range(256)) * 2048
        ranges = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.endswith("already.gguf"):
                    self.send_error(500, "completed file should not be fetched")
                    return
                requested = self.headers.get("Range")
                ranges.append(requested)
                if requested:
                    start = int(requested.removeprefix("bytes=").removesuffix("-"))
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(content)-1}/{len(content)}")
                    self.send_header("Content-Length", str(len(content) - start))
                    self.end_headers()
                    self.wfile.write(content[start:])
                else:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(content)))
                    self.end_headers()
                    self.wfile.write(content[:len(content)//2])
                    self.wfile.flush()
                    self.connection.shutdown(socket.SHUT_RDWR)

            def log_message(self, *_):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                Path(directory, "already.gguf").write_bytes(b"done")
                manifest = [{"path": "already.gguf", "size": 4},
                            {"path": "partial.gguf", "size": len(content)}]
                result = subprocess.run([sys.executable, "-c", DOWNLOAD_SCRIPT,
                    f"http://127.0.0.1:{server.server_port}", directory, json.dumps(manifest)],
                    capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(Path(directory, "partial.gguf").read_bytes(), content)
                self.assertEqual(ranges, [None, f"bytes={len(content)//2}-"])
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
