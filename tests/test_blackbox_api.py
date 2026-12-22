"""Offline tests for the experiment proxy and its environment variables."""

import json
import os
import threading
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from scripts.reproduction import _common, blackbox_api


class FakeUpstreamHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        self.server.received.append({
            "path": self.path,
            "auth": self.headers.get("Authorization"),
            "body": body,
        })
        resp = json.dumps({
            "id": "cmpl-test",
            "model": body.get("model"),
            "choices": [{"message": {"role": "assistant", "content": "ok"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp)))
        self.end_headers()
        self.wfile.write(resp)


class BlackboxApiTests(unittest.TestCase):
    def test_proxy_forwards_maps_aliases_logs_without_secrets_and_enforces_budget(self):
        upstream_srv = HTTPServer(("127.0.0.1", 0), FakeUpstreamHandler)
        upstream_srv.received = []
        up_port = upstream_srv.server_address[1]
        up_thread = threading.Thread(target=upstream_srv.serve_forever, daemon=True)
        up_thread.start()

        with TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "calls.jsonl"
            upstream_key = "synthetic-upstream-key"
            upstream_cfg = blackbox_api.resolve_upstream(
                {
                    "EXPERIMENT_UPSTREAM_API_KEY": upstream_key,
                    "EXPERIMENT_MODEL_CHAT": "provider/example-instruct",
                    "EXPERIMENT_PRICE_CURRENCY": "USD",
                    "EXPERIMENT_PRICE_INPUT_PER_1M": "1.0",
                    "EXPERIMENT_PRICE_OUTPUT_PER_1M": "2.0",
                },
                base_url=f"http://127.0.0.1:{up_port}/v1",
            )
            state = blackbox_api.ProxyState(
                upstream_cfg,
                token="local-tok-123",
                log_path=log_path,
                max_requests=1,
                use_proxy=False,
            )
            proxy_srv = blackbox_api.create_server("127.0.0.1", 0, state)
            px_port = proxy_srv.server_address[1]
            px_thread = threading.Thread(target=proxy_srv.serve_forever, daemon=True)
            px_thread.start()
            try:
                req_models = Request(
                    f"http://127.0.0.1:{px_port}/v1/models",
                    headers={"Authorization": "Bearer local-tok-123"},
                    method="GET",
                )
                with urlopen(req_models, timeout=5) as mresp:
                    mdata = json.loads(mresp.read().decode("utf-8"))
                chat_entry = next(x for x in mdata["data"] if x["id"] == "chat")
                self.assertEqual(chat_entry["upstream_model"], "provider/example-instruct")
                self.assertEqual(chat_entry["pricing"]["tier"], "paid")
                self.assertEqual(chat_entry["pricing"]["input_per_1m"], 1.0)

                req_unauth = Request(
                    f"http://127.0.0.1:{px_port}/v1/chat/completions",
                    data=b'{"model":"chat","messages":[]}',
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(HTTPError) as ctx:
                    urlopen(req_unauth, timeout=5)
                self.assertEqual(ctx.exception.code, 401)

                req_ok = Request(
                    f"http://127.0.0.1:{px_port}/v1/chat/completions",
                    data=json.dumps({"model": "chat", "messages": [{"role": "user", "content": "hi"}]}).encode(),
                    headers={"Content-Type": "application/json", "Authorization": "Bearer local-tok-123"},
                    method="POST",
                )
                with urlopen(req_ok, timeout=5) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(data["model"], "provider/example-instruct")
                self.assertEqual(len(upstream_srv.received), 1)
                self.assertEqual(upstream_srv.received[0]["auth"], f"Bearer {upstream_key}")
                self.assertEqual(upstream_srv.received[0]["path"], "/v1/chat/completions")

                with self.assertRaises(HTTPError) as ctx2:
                    urlopen(req_ok, timeout=5)
                self.assertEqual(ctx2.exception.code, 429)

                log_text = log_path.read_text(encoding="utf-8")
                self.assertNotIn(upstream_key, log_text)
                self.assertNotIn("local-tok-123", log_text)
                entry = json.loads(log_text.strip())
                self.assertEqual(entry["requested_model"], "chat")
                self.assertEqual(entry["resolved_model"], "provider/example-instruct")
                self.assertEqual(entry["usage"]["total_tokens"], 12)
                self.assertEqual(entry["estimated_cost"], {"amount": 0.000014, "currency": "USD"})
            finally:
                proxy_srv.shutdown()
                proxy_srv.server_close()
                upstream_srv.shutdown()
                upstream_srv.server_close()

    def test_common_passthrough_only_when_experiment_url_set(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "run1").mkdir()
            (root / "run2").mkdir()
            env_without = {"PATH": os.environ.get("PATH", ""), "CODEX_API_KEY": "codex-key"}
            with mock.patch.dict(os.environ, env_without, clear=True):
                env1, _ = _common.codex_environment(root / "run1", None, experiment=True)
                cmd1 = _common.codex_command("codex", None, env1)
            self.assertNotIn("EXPERIMENT_API_BASE_URL", env1)
            self.assertNotIn("sandbox_workspace_write.network_access=true", cmd1)

            env_with = {
                "PATH": os.environ.get("PATH", ""),
                "CODEX_API_KEY": "codex-key",
                "EXPERIMENT_API_BASE_URL": "http://127.0.0.1:18080/v1",
                "EXPERIMENT_API_KEY": "local-blackbox",
                "EXPERIMENT_MODEL": "example-model",
            }
            with mock.patch.dict(os.environ, env_with, clear=True):
                env2, secrets2 = _common.codex_environment(root / "run2", None, experiment=True)
                cmd2 = _common.codex_command("codex", None, env2)
            self.assertEqual(env2["EXPERIMENT_API_BASE_URL"], "http://127.0.0.1:18080/v1")
            self.assertEqual(env2["EXPERIMENT_API_KEY"], "local-blackbox")
            self.assertEqual(env2["EXPERIMENT_MODEL"], "example-model")
            self.assertIn(b"local-blackbox", secrets2)
            self.assertIn("sandbox_workspace_write.network_access=true", cmd2)

    def test_check_rejects_credentials_in_displayed_endpoint_and_pricing_defaults_to_none(self):
        with self.assertRaisesRegex(ValueError, "认证信息"):
            blackbox_api.resolve_upstream({}, base_url="https://example.invalid/v1?key=private")
        cfg = blackbox_api.resolve_upstream({"EXPERIMENT_UPSTREAM_API_KEY": "k"}, base_url="https://example.invalid/v1")
        self.assertIsNone(cfg["pricing"])

    def test_load_dotenv_supports_export_inline_comments_and_rejects_bad_content_length(self):
        with TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "custom.env"
            env_file.write_text(
                "export EXPERIMENT_UPSTREAM_API_KEY=up-secret-1 # inline comment\n"
                "export EXPERIMENT_MODEL='provider/model-v1'\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=True):
                loaded = blackbox_api.load_dotenv(env_file)
            self.assertEqual(loaded["EXPERIMENT_UPSTREAM_API_KEY"], "up-secret-1")
            self.assertEqual(loaded["EXPERIMENT_MODEL"], "provider/model-v1")

            up_cfg = blackbox_api.resolve_upstream(loaded, base_url="http://127.0.0.1:9/v1")
            state = blackbox_api.ProxyState(up_cfg, token="tok-abc", use_proxy=False)
            proxy_srv = blackbox_api.create_server("127.0.0.1", 0, state)
            px_port = proxy_srv.server_address[1]
            threading.Thread(target=proxy_srv.serve_forever, daemon=True).start()
            try:
                conn = HTTPConnection("127.0.0.1", px_port, timeout=5)
                conn.putrequest("POST", "/v1/chat/completions")
                conn.putheader("Authorization", "Bearer tok-abc")
                conn.putheader("Content-Type", "application/json")
                conn.putheader("Content-Length", "not-an-int")
                conn.endheaders()
                resp = conn.getresponse()
                self.assertEqual(resp.status, 400)
                conn.close()
            finally:
                proxy_srv.shutdown()
                proxy_srv.server_close()


if __name__ == "__main__":
    unittest.main()
