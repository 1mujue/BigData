"""Shared selection, material and Codex helpers."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from string import Template
from tempfile import TemporaryDirectory, TemporaryFile, gettempdir, mkdtemp
from time import monotonic
from urllib.parse import urlsplit

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parents[1]
DELIVERIES = ROOT / "reproduction"
MANIFEST = ROOT / "data/imports/cs-paper-library/reproduction-materials-60.jsonl"
TASK_FILES = ("task.md", "task_derive.md")
MATERIALS = ("paper.pdf", "paper.json", "repo.md")
DRAFT = "REPRODUCTION_DRAFT"
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "host.docker.internal")


def selection(value):
    numbers = {}
    for field in value.split(","):
        match = re.fullmatch(r"([0-9]{1,2})(?:\s*-\s*([0-9]{1,2}))?", field.strip())
        if not match:
            raise argparse.ArgumentTypeError(f"无效序号或范围：{field!r}")
        start = int(match[1])
        end = int(match[2] or match[1])
        if not 1 <= start <= end <= 60:
            raise argparse.ArgumentTypeError(f"序号范围须在 1–60 内且按升序：{field!r}")
        numbers.update(dict.fromkeys(range(start, end + 1)))
    return list(numbers)


def add_selection(parser):
    parser.add_argument("papers", type=selection, help="论文序号，例如 1,4-17,19,20,21-22,60")
    parser.add_argument("--output", type=Path, default=DELIVERIES, help="论文交付根目录")


def add_proxy(parser):
    parser.add_argument("--proxy", help="本次运行使用的 HTTP(S) 代理，例如 http://127.0.0.1:7897")


def split_url(value):
    # Some urlsplit errors include the original authority, possibly with credentials.
    try:
        return urlsplit(value)
    except ValueError:
        raise ValueError("无法解析 URL，请检查地址格式。") from None


def validate_api_url(value, key):
    url = split_url(value)
    if (url.scheme not in ("http", "https") or not url.hostname or
            url.username is not None or url.query or url.fragment or (key and key in value)):
        raise ValueError("API 地址须为不含认证信息、查询参数或片段的 HTTP(S) URL。")


def ensure_no_proxy(env):
    items = [x.strip() for x in (env.get("no_proxy") or env.get("NO_PROXY") or "").split(",") if x.strip()]
    for host in LOCAL_HOSTS:
        if host not in items:
            items.append(host)
    bypass = ",".join(items)
    env["no_proxy"] = bypass
    env["NO_PROXY"] = bypass


def proxy_env(proxy):
    env = os.environ.copy()
    if proxy:
        url = split_url(proxy)
        if url.scheme not in ("http", "https") or not url.hostname:
            raise ValueError("--proxy 需要一个 HTTP(S) 代理 URL。")
        env.pop("all_proxy", None)
        env.pop("ALL_PROXY", None)
        env.update(dict.fromkeys(("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"), proxy))
        ensure_no_proxy(env)
    elif any(k in env for k in ("http_proxy", "https_proxy", "all_proxy",
                                "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")):
        ensure_no_proxy(env)
    return env


def find_codex(name):
    command = shutil.which(name)
    if not command and name == "codex":
        installed = Path.home() / ".local/bin/codex"
        if installed.is_file() and os.access(installed, os.X_OK):
            return str(installed)
    if not command:
        raise ValueError("找不到 Codex CLI，请先运行 install_codex。")
    return str(Path(command).absolute())


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("需要正整数。")
    return number


def add_agent_options(parser, default_prompt, timeout):
    add_proxy(parser)
    parser.add_argument("--codex", default="codex", help="Codex 可执行文件")
    parser.add_argument("--model", help="Codex 执行任务时使用的模型")
    parser.add_argument("--effort", choices=("minimal", "low", "medium", "high", "xhigh"),
                        help="Codex 推理强度")
    parser.add_argument("--timeout", type=positive_int, default=timeout, help="每篇的 CLI 超时秒数")
    parser.add_argument("--prompt", type=Path, default=SCRIPT_DIR / default_prompt)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path, values):
    path.write_text(json.dumps(values, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha256(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def has_pdf(path):
    if not path.is_file():
        return False
    with path.open("rb") as source:
        return source.read(5) == b"%PDF-"


def run_batch(args, action):
    failures = []
    skipped = 0
    for number in args.papers:
        print(f"[第 {number} 篇]", flush=True)
        try:
            if action(number, args.output.resolve() / f"paper-{number}") is False:
                skipped += 1
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            print(f"第 {number} 篇失败：{error}", file=sys.stderr, flush=True)
            failures.append(number)
    completed = len(args.papers) - len(failures) - skipped
    print(f"本次处理 {completed} 篇，跳过 {skipped} 篇，共 {len(args.papers)} 篇。"
          + (f" 失败序号：{','.join(map(str, failures))}" if failures else ""))
    return int(bool(failures))


def entry(main):
    try:
        return main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"错误：{error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


def task_hashes(paper, allow_draft=False, *, include_derive=True):
    if not has_pdf(paper / "paper.pdf"):
        raise ValueError("缺少有效的 paper.pdf，请先运行 prepare_papers。")
    files = TASK_FILES if include_derive else ("task.md",)
    for name in files:
        path = paper / name
        if not path.is_file():
            raise ValueError(f"缺少 {name}。")
        contents = path.read_text(encoding="utf-8-sig")
        if not contents.strip() or (not allow_draft and DRAFT in contents):
            raise ValueError(f"{name} 为空或仍有草稿标记。")
    return {name: sha256(paper / name) for name in (*files, "paper.pdf")}


def new_run(parent, paper, include_tasks=False, *, include_derive=True, runs_dir="runs"):
    if not has_pdf(paper / "paper.pdf") or not (paper / "paper.json").is_file():
        raise ValueError("缺少 paper.pdf 或 paper.json，请先运行 prepare_papers。")
    runs = parent / runs_dir
    runs.mkdir(parents=True, exist_ok=True)
    run = Path(mkdtemp(prefix="run-", dir=runs))
    work = run / "work"
    work.mkdir()
    (work / ".env").touch()
    task_names = (TASK_FILES if include_derive else ("task.md",)) if include_tasks else ()
    for name in (*MATERIALS, *task_names):
        source = paper / name
        if source.is_file():
            shutil.copyfile(source, work / name)
    for name in ("repo", "materials"):
        source = paper / name
        if source.is_dir():
            if source.is_symlink() or any(path.is_symlink() for path in source.rglob("*")):
                raise ValueError(f"{name}/ 含符号链接，请提供可独立复制的材料。")
            shutil.copytree(source, work / name, ignore=shutil.ignore_patterns(".git", ".env"))
    return run, work


@contextmanager
def execution_directory(work):
    # Some libraries load every ancestor's .env, even after finding the nearest one.
    if not any((parent / ".env").is_file() for parent in work.parents):
        yield work
        return
    base = Path(gettempdir()).resolve()
    if any((parent / ".env").is_file() for parent in (base, *base.parents)):
        raise ValueError("临时目录或其上级含 .env，请将 TMPDIR 指向独立目录。")
    stage = Path(mkdtemp(prefix="paper-run-", dir=base))
    isolated = stage / "work"
    shutil.move(work, isolated)
    try:
        yield isolated
    finally:
        shutil.move(isolated, work)
        stage.rmdir()


def credential_values(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from credential_values(item)
    elif isinstance(value, list):
        for item in value:
            yield from credential_values(item)
    elif isinstance(value, str) and value:
        yield value


USER_DOCKER_SOCKETS = (
    ".docker/run/docker.sock",
    ".orbstack/run/docker.sock",
    ".colima/default/docker.sock",
)


def resolve_docker_host(env=None):
    source = os.environ if env is None else env
    if source.get("DOCKER_HOST"):
        return source["DOCKER_HOST"]
    if Path("/var/run/docker.sock").exists():
        return None
    home = Path.home()
    for rel in USER_DOCKER_SOCKETS:
        sock = home / rel
        if sock.exists():
            return f"unix://{sock}"
    return None


def codex_environment(root, proxy, *, experiment=False):
    keep = {"PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "SSL_CERT_FILE", "SSL_CERT_DIR",
            "DOCKER_HOST",
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
            "http_proxy", "https_proxy", "all_proxy", "no_proxy"}
    env = {key: value for key, value in proxy_env(proxy).items() if key in keep}
    docker_host = resolve_docker_host(env)
    if docker_host:
        env["DOCKER_HOST"] = docker_host
    env.update(SHELL="/bin/bash", TERM="dumb", PYTHONDONTWRITEBYTECODE="1")
    for key in ("HOME", "CODEX_HOME", "TMPDIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR"):
        path = root / key.lower()
        path.mkdir(mode=0o700)
        env[key] = str(path)
    secrets = set()
    for name, value in env.items():
        if name.lower() in ("http_proxy", "https_proxy", "all_proxy") and "@" in value:
            url = split_url(value)
            secrets.update(filter(None, (value, url.password or url.username)))
    key = os.getenv("CODEX_API_KEY") or os.getenv("OPENAI_API_KEY")
    if key:
        env["CODEX_API_KEY"] = key
        secrets.add(key)
    else:
        source = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex") / "auth.json"
        if not source.is_file():
            raise ValueError("找不到 Codex auth.json，请先登录或设置 CODEX_API_KEY 或 OPENAI_API_KEY。")
        auth = Path(env["CODEX_HOME"]) / "auth.json"
        shutil.copyfile(source, auth)
        auth.chmod(0o600)
        secrets.update(credential_values(read_json(auth)))

    if experiment and (exp_base := os.getenv("EXPERIMENT_API_BASE_URL")):
        exp_key = os.getenv("EXPERIMENT_API_KEY")
        validate_api_url(exp_base, exp_key)
        env["EXPERIMENT_API_BASE_URL"] = exp_base
        if exp_key:
            env["EXPERIMENT_API_KEY"] = exp_key
            secrets.add(exp_key)
        exp_model = os.getenv("EXPERIMENT_MODEL")
        if exp_model:
            env["EXPERIMENT_MODEL"] = exp_model
        ensure_no_proxy(env)
    return env, sorted((s.encode() for s in secrets), key=len, reverse=True)


def codex_command(codex, model, env, effort=None):
    # --skip-git-repo-check permits non-repos but does not stop project discovery.
    command = [codex, "--no-daemon", "exec", "--sandbox", "workspace-write",
               "--skip-git-repo-check", "--json", "--ephemeral", "--ignore-user-config",
               "--ignore-rules", "-c", 'approval_policy="never"', "-c", "project_root_markers=[]",
               "-c", "project_doc_max_bytes=0", "-c", "mcp_servers={}", "-c", "features.apps=false",
               "-c", "features.plugins=false", "-c", "features.hooks=false",
               "-c", "skills.include_instructions=false", "-c", "skills.bundled.enabled=false",
               "-c", "allow_login_shell=false", "-c", 'shell_environment_policy.exclude=["CODEX_API_KEY"]']
    if "EXPERIMENT_API_BASE_URL" in env:
        command.extend(("-c", "sandbox_workspace_write.network_access=true"))
    if model:
        command.extend(("--model", model))
    if effort:
        command.extend(("-c", f"model_reasoning_effort={json.dumps(effort)}"))

    base = os.getenv("CODEX_BASE_URL") or os.getenv("OPENAI_BASE_URL")
    if "CODEX_API_KEY" in env and base:
        validate_api_url(base, env["CODEX_API_KEY"])
        provider = ('{name="Reproduction",wire_api="responses",env_key="CODEX_API_KEY",'
                    'base_url=' + json.dumps(base) + '}')
        command.extend(("-c", 'model_provider="reproduction"', "-c", "model_providers.reproduction=" + provider))
    return [*command, "-"]


@contextmanager
def codex_log(path, env, replacements):
    # Keep unfiltered CLI output out of the delivery, including on timeout.
    with TemporaryFile(dir=env["TMPDIR"]) as stream:
        try:
            yield stream
        finally:
            stream.seek(0)
            with path.open("wb") as output:
                for line in stream:
                    for value, replacement in replacements.items():
                        line = line.replace(value, replacement)
                    output.write(line)


def redact_command(command, replacements):
    decoded = [(key.decode("utf-8", errors="surrogateescape"),
                value.decode("utf-8", errors="surrogateescape"))
               for key, value in replacements.items()]
    sanitized = []
    for arg in command:
        for source, target in decoded:
            arg = arg.replace(source, target)
        sanitized.append(arg)
    return sanitized


def run_codex(args, codex, run, work, *, input_hashes, experiment=False):
    title = read_json(work / "paper.json")["title"]
    template = Template(args.prompt.read_text(encoding="utf-8-sig"))
    started = monotonic()
    record = {"started_at": datetime.now(UTC).isoformat(), "command": [],
              "timeout_seconds": args.timeout, "input_sha256": input_hashes, "status": "launch_error"}
    print(f"运行记录：{run}", flush=True)
    try:
        with TemporaryDirectory(prefix="paper-codex-") as temp, execution_directory(work) as cwd:
            prompt = template.substitute(
                paper_title=title, paper_dir=cwd, task_path="task.md", derive_path="task_derive.md",
                pdf_path="paper.pdf", output_dir=cwd,
            )
            (run / "prompt.md").write_text(prompt, encoding="utf-8")
            root = Path(temp).resolve()
            env, secrets = codex_environment(root, args.proxy, experiment=experiment)
            redact = dict.fromkeys(secrets, b"[REDACTED]")
            redact[os.fsencode(cwd)] = b"."
            redact[os.fsencode(root)] = b"[SESSION]"
            home = Path.home()
            if home != home.parent:
                redact[os.fsencode(home)] = b"~"
            command = codex_command(codex, args.model, env, args.effort)
            record["command"] = redact_command(command, redact)
            with codex_log(run / "trace.jsonl", env, redact) as trace, \
                    codex_log(run / "stderr.log", env, redact) as errors:
                result = subprocess.run(command, cwd=cwd, input=prompt.encode("utf-8"),
                                        stdout=trace, stderr=errors, timeout=args.timeout,
                                        env=env, check=False)
        record.update(status="cli_exited", return_code=result.returncode)
        if result.returncode:
            raise ValueError(f"Codex 退出码 {result.returncode}，请查看 stderr.log 和 trace.jsonl。")
    except subprocess.TimeoutExpired as error:
        record["status"] = "timed_out"
        raise ValueError(f"Codex 超时（{args.timeout} 秒），已保留轨迹。") from error
    except KeyboardInterrupt:
        record["status"] = "interrupted"
        raise
    finally:
        record["elapsed_seconds"] = round(monotonic() - started, 3)
        write_json(run / "run.json", record)
