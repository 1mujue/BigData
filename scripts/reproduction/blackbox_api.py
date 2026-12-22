"""Host an OpenAI-compatible experiment proxy and record per-request usage."""

import argparse
import json
import os
import sys
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from ._common import positive_int, validate_api_url

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ENV_FILE = ROOT / ".env"
ALIAS_PREFIX = "EXPERIMENT_MODEL_"


def strip_env_value(raw_value):
    val = raw_value.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        return val[1:-1]
    for marker in (" #", "\t#"):
        idx = val.find(marker)
        if idx != -1:
            val = val[:idx].rstrip()
    return val


def load_dotenv(path=None):
    """Read one KEY=VALUE file, giving the process environment precedence."""
    env = dict(os.environ)
    path = path or env.get("EXPERIMENT_ENV_FILE")
    if not path and not DEFAULT_ENV_FILE.exists():
        return env
    source = Path(path).expanduser() if path else DEFAULT_ENV_FILE
    for raw in source.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("export ", "export\t")):
            line = line[6:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            env.setdefault(key, strip_env_value(value))
    return env


def resolve_pricing(env):
    """Resolve optional per-1M-token pricing metadata when explicitly configured."""
    in_raw = env.get("EXPERIMENT_PRICE_INPUT_PER_1M")
    out_raw = env.get("EXPERIMENT_PRICE_OUTPUT_PER_1M")
    if in_raw is None and out_raw is None:
        return None
    in_price = float(in_raw) if in_raw is not None else 0.0
    out_price = float(out_raw) if out_raw is not None else 0.0
    if in_price < 0 or out_price < 0:
        raise ValueError("模型单价不能为负数。")
    currency = env.get("EXPERIMENT_PRICE_CURRENCY") or "USD"
    tier = env.get("EXPERIMENT_PRICE_TIER") or ("free" if in_price == 0.0 and out_price == 0.0 else "paid")
    return {
        "currency": currency,
        "input_per_1m": in_price,
        "output_per_1m": out_price,
        "tier": tier,
    }


def estimate_cost(usage, pricing):
    if not isinstance(usage, dict) or not pricing:
        return None
    prompt_tokens = usage.get("prompt_tokens")
    completion_tokens = usage.get("completion_tokens")
    if not isinstance(prompt_tokens, (int, float)) or not isinstance(completion_tokens, (int, float)):
        return None
    amount = (prompt_tokens * pricing["input_per_1m"] + completion_tokens * pricing["output_per_1m"]) / 1_000_000.0
    return {"amount": round(amount, 8), "currency": pricing["currency"]}


def resolve_upstream(env, *, base_url=None, key_env=None, default_model=None):
    """Resolve upstream base_url, api_key, optional model aliases, and optional pricing."""
    aliases = {}
    for key, value in sorted(env.items()):
        if key.startswith(ALIAS_PREFIX) and value:
            alias = key.removeprefix(ALIAS_PREFIX).lower()
            if alias:
                aliases[alias] = value
    explicit_model = default_model or env.get("EXPERIMENT_MODEL") or ""

    source = key_env or "EXPERIMENT_UPSTREAM_API_KEY"
    api_key = env.get(source, "")
    if not api_key and not key_env:
        source = "(unset)"

    raw_base = (base_url or env.get("EXPERIMENT_UPSTREAM_BASE_URL") or "").strip().rstrip("/")
    if raw_base:
        validate_api_url(raw_base, api_key)

    return {
        "base_url": raw_base,
        "api_key": api_key,
        "key_source": source,
        "aliases": aliases,
        "default_model": explicit_model,
        "pricing": resolve_pricing(env),
    }


def make_opener(use_proxy=True):
    if not use_proxy:
        return build_opener(ProxyHandler({}))
    proxies = {}
    for scheme in ("http", "https"):
        val = os.environ.get(f"{scheme}_proxy") or os.environ.get(f"{scheme.upper()}_PROXY")
        if val and val.startswith(("http://", "https://")):
            proxies[scheme] = val
    return build_opener(ProxyHandler(proxies)) if proxies else build_opener(ProxyHandler({}))


def is_allowed_v1_path(path):
    return path.startswith("/v1/") and len(path) > 4 and ".." not in path.split("/")


class ProxyState:
    def __init__(self, upstream, *, token, log_path=None, max_requests=0, timeout=120, use_proxy=False):
        self.upstream = upstream
        self.token = token
        self.log_path = Path(log_path) if log_path else None
        self.max_requests = max_requests
        self.timeout = timeout
        self.opener = make_opener(use_proxy=use_proxy)
        self.lock = threading.Lock()
        self.count = 0
        if self.log_path:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def next_request_id(self):
        with self.lock:
            if self.max_requests and self.count >= self.max_requests:
                return None
            self.count += 1
            return self.count

    def record(self, entry):
        if not self.log_path:
            return
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with self.lock, self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(line)


def build_handler(state: ProxyState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            # Keep stdout/stderr clean and never log headers.
            return

        def _send_json(self, status, payload, *, close=False):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if close:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            self.wfile.write(body)

        def _check_auth(self):
            auth = self.headers.get("Authorization", "")
            return auth == f"Bearer {state.token}"

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/health":
                self._send_json(200, {"ok": True, "requests": state.count})
                return
            if path == "/v1/models":
                if not self._check_auth():
                    self._send_json(401, {"error": {"message": "Unauthorized"}})
                    return
                pricing = state.upstream.get("pricing")
                data = []
                seen = set()
                default_model = state.upstream.get("default_model")
                if default_model:
                    resolved = state.upstream["aliases"].get(default_model.lower(), default_model)
                    item = {"id": default_model, "object": "model", "upstream_model": resolved}
                    if pricing is not None:
                        item["pricing"] = pricing
                    data.append(item)
                    seen.add(default_model)
                for alias_id, upstream_model in state.upstream["aliases"].items():
                    if alias_id in seen:
                        continue
                    item = {"id": alias_id, "object": "model", "upstream_model": upstream_model}
                    if pricing is not None:
                        item["pricing"] = pricing
                    data.append(item)
                self._send_json(200, {"object": "list", "data": data})
                return
            self._send_json(404, {"error": {"message": f"Unsupported endpoint: {path}"}})

        def do_POST(self):
            path = urlsplit(self.path).path
            if not is_allowed_v1_path(path):
                self._send_json(404, {"error": {"message": f"Unsupported endpoint: {path}"}})
                return
            if not self._check_auth():
                self._send_json(401, {"error": {"message": "Unauthorized"}})
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"error": {"message": "Invalid Content-Length"}}, close=True)
                return
            if length < 0:
                self._send_json(400, {"error": {"message": "Invalid Content-Length"}}, close=True)
                return
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(400, {"error": {"message": "Invalid JSON body"}})
                return
            if not isinstance(payload, dict):
                self._send_json(400, {"error": {"message": "JSON body must be an object"}})
                return

            requested_model = payload.get("model") or state.upstream["default_model"]
            if not requested_model or not isinstance(requested_model, str):
                self._send_json(400, {"error": {"message": "Missing model in request and no default model configured"}})
                return

            req_id = state.next_request_id()
            if req_id is None:
                self._send_json(429, {"error": {"message": f"Request budget exceeded ({state.max_requests})."}})
                return

            resolved_model = state.upstream["aliases"].get(requested_model.lower(), requested_model)
            payload["model"] = resolved_model

            upstream_url = state.upstream["base_url"] + path.removeprefix("/v1")
            out_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            req = Request(
                upstream_url,
                data=out_bytes,
                method="POST",
                headers={
                    "Authorization": f"Bearer {state.upstream['api_key']}",
                    "Content-Type": "application/json",
                    "User-Agent": "BigData-course-reproduction/1.0",
                },
            )

            started = monotonic()
            status = 502
            resp_body = b""
            content_type = "application/json; charset=utf-8"
            error_msg = None
            try:
                with state.opener.open(req, timeout=state.timeout) as resp:
                    status = resp.status
                    resp_body = resp.read()
                    content_type = resp.headers.get("Content-Type", content_type)
            except HTTPError as err:
                status = err.code
                resp_body = err.read()
                content_type = err.headers.get("Content-Type", content_type) if err.headers else content_type
                error_msg = f"HTTP {err.code}"
            except (URLError, TimeoutError, OSError) as err:
                status = 502
                error_msg = type(err).__name__
                resp_body = json.dumps({"error": {"message": f"Upstream error: {error_msg}"}}).encode("utf-8")

            elapsed = round(monotonic() - started, 3)
            usage = None
            try:
                parsed_resp = json.loads(resp_body.decode("utf-8"))
                if isinstance(parsed_resp, dict):
                    usage = parsed_resp.get("usage")
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass

            state.record({
                "id": req_id,
                "timestamp": datetime.now(UTC).isoformat(),
                "path": path,
                "requested_model": requested_model,
                "resolved_model": resolved_model,
                "status": status,
                "elapsed_seconds": elapsed,
                "usage": usage,
                "estimated_cost": estimate_cost(usage, state.upstream.get("pricing")),
                "error": error_msg,
            })

            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(resp_body)))
            self.end_headers()
            self.wfile.write(resp_body)

    return Handler


def create_server(host, port, state: ProxyState):
    return ThreadingHTTPServer((host, port), build_handler(state))


def non_negative_int(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("需要非负整数。")
    return number


def port_number(value):
    number = int(value)
    if not 0 <= number <= 65535:
        raise argparse.ArgumentTypeError("端口号须在 0–65535 之间。")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description="检查黑盒实验模型配置或启动 OpenAI 兼容代理")
    parser.add_argument("--env-file", type=Path, help="指定配置文件，优先于 EXPERIMENT_ENV_FILE，默认使用仓库根目录的 .env")
    parser.add_argument("--upstream-url", help="覆盖上游 OpenAI 兼容 API 基地址（须含版本路径前缀，如 https://.../v1）")
    parser.add_argument("--key-env", help="指定读取上游密钥的环境变量名（默认 EXPERIMENT_UPSTREAM_API_KEY）")
    parser.add_argument("--model", help="缺省转发模型（请求未指定 model 时使用，也可由 EXPERIMENT_MODEL 设置）")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("check", help="离线检查配置和可选别名映射")

    p_serve = sub.add_parser("serve", help="启动本地 OpenAI 兼容代理服务")
    p_serve.add_argument("--host", default="127.0.0.1", help="监听地址（容器访问可用 0.0.0.0）")
    p_serve.add_argument("--port", type=port_number, default=18080, help="监听端口")
    p_serve.add_argument("--token", help="覆盖 EXPERIMENT_API_KEY 指定的本地代理令牌")
    p_serve.add_argument("--log", type=Path, help="请求统计 JSONL 落盘路径")
    p_serve.add_argument("--max-requests", type=non_negative_int, default=0, help="可选请求上限（0 表示不限制）")
    p_serve.add_argument("--timeout", type=positive_int, default=120, help="单次上游请求超时秒数")
    p_serve.add_argument("--use-proxy", action="store_true", help="转发上游时使用当前环境 HTTP(S) 代理")

    args = parser.parse_args(argv)
    try:
        env = load_dotenv(args.env_file)
    except OSError as error:
        parser.error(f"无法读取环境配置文件（{error.strerror}）。")
    try:
        upstream = resolve_upstream(env, base_url=args.upstream_url, key_env=args.key_env, default_model=args.model)
    except ValueError as error:
        parser.error(str(error))

    if args.command == "check":
        ready = bool(upstream["base_url"] and upstream["api_key"])
        print(json.dumps({
            "upstream_base_url": upstream["base_url"] or None,
            "key_source": upstream["key_source"],
            "key_configured": bool(upstream["api_key"]),
            "default_model": upstream["default_model"] or None,
            "aliases": upstream["aliases"],
            "pricing": upstream["pricing"],
        }, ensure_ascii=False, indent=2))
        return 0 if ready else 1

    if not upstream["base_url"]:
        print("错误：未配置上游实验 API 地址（请设置 EXPERIMENT_UPSTREAM_BASE_URL 或传入 --upstream-url）。", file=sys.stderr)
        return 2
    if not upstream["api_key"]:
        print(f"错误：未找到可用的上游实验 API 密钥（请配置 {upstream['key_source']}）。", file=sys.stderr)
        return 2

    token = args.token or env.get("EXPERIMENT_API_KEY")
    if not token or token == upstream["api_key"]:
        parser.error("请设置与上游密钥不同的本地代理令牌 EXPERIMENT_API_KEY。")
    state = ProxyState(
        upstream,
        token=token,
        log_path=args.log,
        max_requests=args.max_requests,
        timeout=args.timeout,
        use_proxy=args.use_proxy,
    )
    server = create_server(args.host, args.port, state)
    actual_port = server.server_address[1]
    display_host = "127.0.0.1" if args.host in ("0.0.0.0", "") else args.host
    print(f"黑盒实验 API 代理已启动：http://{args.host}:{actual_port}/v1 -> {upstream['base_url']}", flush=True)
    print(f"  export EXPERIMENT_API_BASE_URL=http://{display_host}:{actual_port}/v1", flush=True)
    print("  请将 EXPERIMENT_API_KEY 设为本次启动使用的本地代理令牌。", flush=True)
    if upstream["default_model"]:
        print(f"  export EXPERIMENT_MODEL={upstream['default_model']}", flush=True)
    if args.host in ("0.0.0.0", "::", ""):
        print(f"  （容器内访问地址：http://host.docker.internal:{actual_port}/v1；"
              "Linux 原生 Docker 需加 --add-host=host.docker.internal:host-gateway）", flush=True)
    else:
        print("  （当前仅监听本地回环地址；如需从 Linux/WSL 容器访问，请加 --host 0.0.0.0 启动）", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
