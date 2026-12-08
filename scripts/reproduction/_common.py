"""Shared selection, material and Codex helpers."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from string import Template
import subprocess
import sys
from tempfile import mkdtemp
from time import monotonic
from urllib.parse import urlsplit


SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parents[1]
DELIVERIES = ROOT / "reproduction"
MANIFEST = ROOT / "data/imports/cs-paper-library/reproduction-materials-60.jsonl"
TASK_FILES = ("task.md", "task_derive.md")
MATERIALS = ("paper.pdf", "paper.json", "repo.md")
DRAFT = "REPRODUCTION_DRAFT"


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


def proxy_env(proxy):
    env = os.environ.copy()
    if proxy:
        url = urlsplit(proxy)
        if url.scheme not in ("http", "https") or not url.hostname:
            raise ValueError("--proxy 需要一个 HTTP(S) 代理 URL。")
        env.update(dict.fromkeys(("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"), proxy))
        bypass = env.get("no_proxy") or env.get("NO_PROXY") or ""
        bypass = ",".join(filter(None, (bypass, "localhost", "127.0.0.1", "::1")))
        env.update(no_proxy=bypass, NO_PROXY=bypass)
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
    parser.add_argument("--model", help="小组统一的模型")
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


def task_hashes(paper, allow_draft=False):
    if not has_pdf(paper / "paper.pdf"):
        raise ValueError("缺少有效的 paper.pdf，请先运行 prepare_papers。")
    for name in TASK_FILES:
        path = paper / name
        if not path.is_file():
            raise ValueError(f"缺少 {name}。")
        contents = path.read_text(encoding="utf-8-sig")
        if not contents.strip() or (not allow_draft and DRAFT in contents):
            raise ValueError(f"{name} 为空或仍有草稿标记。")
    return {name: sha256(paper / name) for name in (*TASK_FILES, "paper.pdf")}


def new_run(parent, paper, include_tasks=False):
    if not has_pdf(paper / "paper.pdf") or not (paper / "paper.json").is_file():
        raise ValueError("缺少 paper.pdf 或 paper.json，请先运行 prepare_papers。")
    runs = parent / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    run = Path(mkdtemp(prefix="run-", dir=runs))
    work = run / "work"
    work.mkdir()
    for name in (*MATERIALS, *(TASK_FILES if include_tasks else ())):
        source = paper / name
        if source.is_file():
            shutil.copyfile(source, work / name)
    for name in ("repo", "materials"):
        source = paper / name
        if source.is_dir():
            if source.is_symlink() or any(path.is_symlink() for path in source.rglob("*")):
                raise ValueError(f"{name}/ 含符号链接，请提供可独立复制的材料。")
            shutil.copytree(source, work / name, ignore=shutil.ignore_patterns(".git"))
    return run, work


def run_codex(args, codex, run, work, *, input_hashes):
    title = read_json(work / "paper.json")["title"]
    prompt = Template(args.prompt.read_text(encoding="utf-8-sig")).substitute(
        paper_title=title, paper_dir=work, task_path="task.md", derive_path="task_derive.md",
        pdf_path="paper.pdf", output_dir=work,
    )
    (run / "prompt.md").write_text(prompt, encoding="utf-8")
    command = [codex, "-c", 'approval_policy="never"', "exec", "--sandbox", "workspace-write",
               "--skip-git-repo-check", "--json"]
    if args.model:
        command.extend(("--model", args.model))
    command.append("-")
    started = monotonic()
    record = {"started_at": datetime.now(timezone.utc).isoformat(), "command": command,
              "timeout_seconds": args.timeout, "input_sha256": input_hashes, "status": "launch_error"}
    print(f"运行记录：{run}", flush=True)
    try:
        with (run / "trace.jsonl").open("wb") as trace, (run / "stderr.log").open("wb") as errors:
            result = subprocess.run(command, cwd=work, input=prompt.encode("utf-8"),
                                    stdout=trace, stderr=errors, timeout=args.timeout,
                                    env=proxy_env(args.proxy), check=False)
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
