"""Run an independent Codex judging session symmetrically for agent or human deliveries."""

import argparse
import os
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from ._common import (
    add_agent_options,
    add_selection,
    entry,
    find_codex,
    new_run,
    positive_int,
    proxy_env,
    read_json,
    resolve_docker_host,
    run_batch,
    run_codex,
    sha256,
    task_hashes,
    write_json,
)
from .design_tasks import APPROVAL
from .run_agent import OUTPUTS


def copy_submission(lane: Path, target: Path):
    target.mkdir()
    found = False
    for name in OUTPUTS:
        source = lane / name
        if source.is_dir():
            if source.is_symlink() or any(p.is_symlink() for p in source.rglob("*")):
                raise ValueError(f"{source} 含符号链接，无法独立复制评审。")
            shutil.copytree(source, target / name,
                            ignore=shutil.ignore_patterns(".git", "__pycache__", ".env", "judge.md"))
            if any(p.is_file() and p.stat().st_size for p in (target / name).rglob("*")):
                found = True
    trace = lane / ("trace.jsonl" if lane.name == "reproduction_agent" else "trace.md")
    if trace.is_file() and trace.stat().st_size:
        if trace.is_symlink():
            raise ValueError(f"{trace} 为符号链接，无法独立复制评审。")
        shutil.copyfile(trace, target / trace.name)
        found = True
    if not found:
        raise ValueError(f"{lane} 缺少可评审的复现产物。")
    target.chmod(target.stat().st_mode | 0o555)
    for item in target.rglob("*"):
        mode = item.stat().st_mode
        item.chmod(mode | (0o555 if item.is_dir() else 0o444))


def tree_hashes(directory: Path):
    return {
        str(path.relative_to(directory)): ("symlink" if path.is_symlink() else sha256(path))
        for path in sorted(directory.rglob("*"))
        if path.is_file() or path.is_symlink()
    }


def run_host_offline_check(docker_bin, tag, submission: Path, dest: Path, *, env, timeout=300, built=False, skip=False):
    log_path = dest / "offline_check.log"
    record_path = dest / "offline_check.json"
    script = submission / "env" / "offline_check.sh"
    record = {
        "checked_at": datetime.now(UTC).isoformat(),
        "script": "env/offline_check.sh",
        "timeout_seconds": timeout,
        "status": "skipped",
        "return_code": None,
        "elapsed_seconds": 0.0,
        "command": [],
        "note": "",
    }
    if skip:
        record["note"] = "按命令行选项跳过宿主机断网容器重放检查。"
        log_path.write_text(record["note"] + "\n", encoding="utf-8")
        write_json(record_path, record)
        return record
    if not script.is_file() or script.is_symlink():
        record.update(status="not_provided", note="提交中未提供 env/offline_check.sh，由评审结合 env/README.md 与本地脚本核验。")
        log_path.write_text(record["note"] + "\n", encoding="utf-8")
        write_json(record_path, record)
        return record
    if not built:
        record.update(status="build_failed", note="因宿主机镜像构建未通过，未执行断网容器重放。")
        log_path.write_text(record["note"] + "\n", encoding="utf-8")
        write_json(record_path, record)
        return record

    clean_env = {k: v for k, v in env.items() if k in ("PATH", "HOME", "TMPDIR", "DOCKER_HOST", "LANG", "LC_ALL")}
    mount = f"{submission.resolve()}:/submission:ro"
    shell_cmd = (
        "set -e; "
        "if [ ! -f env/offline_check.sh ]; then "
        "mkdir -p /tmp/submission && cp -R /submission/. /tmp/submission/ "
        "&& (chmod -R u+w /tmp/submission 2>/dev/null || true) && cd /tmp/submission; "
        "fi; "
        "first=$(sed -n '1p' env/offline_check.sh 2>/dev/null || true); "
        "case \"$first\" in "
        "'#!'*sh*) case \"$first\" in *bash*) runner=bash ;; *) runner=sh ;; esac ;; "
        "*) runner=bash ;; "
        "esac; "
        "if [ \"$runner\" = bash ] && command -v bash >/dev/null 2>&1; then "
        "exec bash env/offline_check.sh; "
        "else exec sh env/offline_check.sh; fi"
    )
    cmd = [
        docker_bin, "run", "--rm", "--network", "none",
        "--entrypoint", "sh", "-v", mount,
        tag, "-c", shell_cmd,
    ]
    record["command"] = [
        "docker", "run", "--rm", "--network", "none",
        "--entrypoint", "sh", "-v", "submission:/submission:ro",
        tag, "-c", shell_cmd,
    ]
    started = monotonic()
    try:
        proc = subprocess.run(
            cmd, cwd=submission, env=clean_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout, check=False,
        )
        output = proc.stdout.decode("utf-8", errors="replace")
        log_path.write_text(output, encoding="utf-8")
        record["return_code"] = proc.returncode
        if proc.returncode == 0:
            record.update(status="passed", note="宿主机在新建镜像中以 --network none 断网成功执行 env/offline_check.sh。")
        else:
            record.update(status="failed", note=f"断网执行 env/offline_check.sh 失败，退出码 {proc.returncode}。")
    except subprocess.TimeoutExpired as error:
        partial = (error.stdout or b"").decode("utf-8", errors="replace")
        log_path.write_text(partial + f"\n[TIMEOUT after {timeout}s]\n", encoding="utf-8")
        record.update(status="timed_out", note=f"断网执行 env/offline_check.sh 超时（{timeout} 秒）。")
    finally:
        record["elapsed_seconds"] = round(monotonic() - started, 3)
        write_json(record_path, record)
    return record


def run_host_docker_check(submission: Path, dest: Path, *, proxy=None, timeout=300, offline_timeout=300, skip=False):
    dest.mkdir(parents=True, exist_ok=True)
    log_path = dest / "docker_build.log"
    record_path = dest / "docker_build.json"
    dockerfile = submission / "env" / "Dockerfile"
    record = {
        "checked_at": datetime.now(UTC).isoformat(),
        "context": "submission",
        "dockerfile": "env/Dockerfile",
        "timeout_seconds": timeout,
        "status": "skipped",
        "return_code": None,
        "elapsed_seconds": 0.0,
        "command": [],
        "note": "",
    }
    if skip:
        record["note"] = "按命令行选项跳过宿主机 Docker 构建检查。"
        log_path.write_text(record["note"] + "\n", encoding="utf-8")
        write_json(record_path, record)
        run_host_offline_check(None, "", submission, dest, env={}, timeout=offline_timeout, built=False, skip=True)
        return record
    if not dockerfile.is_file():
        record.update(status="no_dockerfile", note="提交中缺少 env/Dockerfile。")
        log_path.write_text(record["note"] + "\n", encoding="utf-8")
        write_json(record_path, record)
        run_host_offline_check(None, "", submission, dest, env={}, timeout=offline_timeout, built=False, skip=False)
        return record
    docker_bin = shutil.which("docker")
    if not docker_bin:
        record.update(status="docker_unavailable", note="宿主机未找到 docker 命令。")
        log_path.write_text(record["note"] + "\n", encoding="utf-8")
        write_json(record_path, record)
        raise ValueError("宿主机未找到 docker 命令，无法实测构建；如需跳过请显式传入 --skip-docker-check。")

    env = proxy_env(proxy)
    docker_host = resolve_docker_host(env)
    if docker_host:
        env["DOCKER_HOST"] = docker_host
    tag = f"bigdata-judge-{os.getpid()}-{int(monotonic() * 1000)}"
    cmd = [docker_bin, "build", "-f", "env/Dockerfile", "-t", tag, "."]
    record["command"] = ["docker", "build", "-f", "env/Dockerfile", "-t", tag, "."]
    started = monotonic()
    built = False
    try:
        proc = subprocess.run(
            cmd, cwd=submission, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout, check=False,
        )
        output = proc.stdout.decode("utf-8", errors="replace")
        log_path.write_text(output, encoding="utf-8")
        record["return_code"] = proc.returncode
        if proc.returncode == 0:
            built = True
            record["status"] = "passed"
            record["note"] = "宿主机以最终交付目录为构建上下文成功完成 docker build。"
        elif any(msg in output.lower() for msg in (
            "cannot connect to the docker daemon",
            "is the docker daemon running",
            "failed to connect to the docker",
            "if the daemon is running",
        )):
            record["status"] = "docker_unavailable"
            record["note"] = "宿主机 Docker 守护进程未运行或无法连接。"
            raise ValueError("宿主机 Docker 守护进程未运行，请先启动 Docker（或显式传入 --skip-docker-check）后再评审。")
        else:
            record["status"] = "failed"
            record["note"] = f"宿主机 docker build 失败，退出码 {proc.returncode}。"
    except subprocess.TimeoutExpired as error:
        partial = (error.stdout or b"").decode("utf-8", errors="replace")
        log_path.write_text(partial + f"\n[TIMEOUT after {timeout}s]\n", encoding="utf-8")
        record.update(status="timed_out", note=f"宿主机 docker build 超时（{timeout} 秒）。")
    finally:
        record["elapsed_seconds"] = round(monotonic() - started, 3)
        write_json(record_path, record)
        try:
            run_host_offline_check(
                docker_bin, tag, submission, dest,
                env=env, timeout=offline_timeout, built=built, skip=False,
            )
        finally:
            if built:
                subprocess.run([docker_bin, "rmi", "-f", tag], env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    return record


def new_judge_run(lane: Path, paper: Path, *, proxy=None, docker_timeout=300, offline_timeout=300, skip_docker_check=False):
    run, work = new_run(lane, paper, include_tasks=True, include_derive=True, runs_dir="judge_runs")
    copy_submission(lane, work / "submission")
    run_host_docker_check(work / "submission", work / "host_checks",
                          proxy=proxy, timeout=docker_timeout,
                          offline_timeout=offline_timeout, skip=skip_docker_check)
    return run, work


def judge_one(args, codex, paper: Path):
    approval = paper / APPROVAL
    if not approval.is_file():
        raise ValueError("任务尚未定稿，请先运行 design_tasks --approve。")
    expected = read_json(approval)["sha256"]
    if task_hashes(paper) != expected:
        raise ValueError("原论文或任务文件自定稿后已变动，请复核并重新定稿。")
    lane = paper / f"reproduction_{args.route}"
    if not lane.is_dir():
        raise ValueError(f"缺少复现目录：{lane}")

    codex = find_codex(codex)
    run, work = new_judge_run(
        lane, paper, proxy=args.proxy,
        docker_timeout=args.docker_timeout, offline_timeout=args.offline_timeout,
        skip_docker_check=args.skip_docker_check,
    )
    if task_hashes(work) != expected:
        raise ValueError("任务文件在复制期间发生变化，请重新运行。")

    frozen_submission = tree_hashes(work / "submission")
    frozen_checks = tree_hashes(work / "host_checks")
    run_codex(args, codex, run, work, input_hashes=expected)
    if task_hashes(work) != expected:
        raise ValueError("评审会话改动了已定稿的输入文件，请检查运行目录。")
    if tree_hashes(work / "submission") != frozen_submission or tree_hashes(work / "host_checks") != frozen_checks:
        raise ValueError("评审会话改动了被测提交或宿主机预检记录，请检查运行目录。")

    report = work / "judge.md"
    if not report.is_file() or report.is_symlink() or not report.stat().st_size:
        raise ValueError("评审会话未生成有效的 judge.md。")

    dest = lane / "judge.md"
    if dest.is_symlink():
        raise ValueError("评审报告目标为符号链接，已保留本次运行目录。")
    if dest.exists():
        shutil.copyfile(dest, run / "previous_judge.md")
    shutil.copyfile(report, dest)
    print(f"独立评审报告：{dest}（记录：{run}）")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_selection(parser)
    parser.add_argument("--route", required=True, choices=("agent", "human"),
                        help="评审哪条路线的提交（agent 或 human）")
    parser.add_argument("--skip-docker-check", action="store_true",
                        help="跳过评审前的宿主机 docker build 实测")
    parser.add_argument("--docker-timeout", type=positive_int, default=300,
                        help="宿主机 docker build 实测的超时秒数")
    parser.add_argument("--offline-timeout", type=positive_int, default=300,
                        help="宿主机断网执行 env/offline_check.sh 的超时秒数")
    add_agent_options(parser, "judge_prompt.md", 1800)
    args = parser.parse_args()
    return run_batch(args, lambda _, paper: judge_one(args, args.codex, paper))


if __name__ == "__main__":
    raise SystemExit(entry(main))
