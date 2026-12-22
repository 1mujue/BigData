"""Run Codex on approved paper tasks and collect isolated attempts."""

import argparse
import shutil
from datetime import UTC, datetime
from tempfile import mkdtemp

from ._common import (
    add_agent_options,
    add_selection,
    entry,
    find_codex,
    new_run,
    read_json,
    run_batch,
    run_codex,
    task_hashes,
)
from .design_tasks import APPROVAL

OUTPUTS = ("env", "src", "results")


def validate_outputs(work, *, trace=None):
    if trace is not None:
        if (work / "judge.md").exists():
            raise ValueError("执行产物中含评审报告，请检查本次运行目录。")
        if not trace.is_file() or not trace.stat().st_size:
            raise ValueError("缺少 Agent 运行轨迹。")
    for name in ("env/Dockerfile", "env/README.md"):
        path = work / name
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"缺少复现产物 {name}。")
    for name in ("src", "results"):
        if not any(path.is_file() and path.stat().st_size for path in (work / name).rglob("*")):
            raise ValueError(f"缺少 {name}/ 下的复现产物。")
    for name in OUTPUTS:
        path = work / name
        if path.is_symlink():
            raise ValueError(f"{name} 不能是符号链接。")
        for item in path.rglob("*"):
            if item.is_symlink() or item.name in (".env", "judge.md"):
                raise ValueError(f"交付目录含符号链接、.env 或评审报告：{item.relative_to(work)}。")


def execution_hashes(expected):
    return {name: expected[name] for name in ("task.md", "paper.pdf")}


def previous_output(lane, expected):
    recorded_run = False
    exec_expected = execution_hashes(expected) if expected is not None else None
    for run in (lane / "runs").glob("run-*"):
        record_path = run / "run.json"
        if not record_path.is_file():
            continue
        record = read_json(record_path)
        if record.get("return_code") != 0:
            continue
        recorded_run = True
        if expected is not None and record.get("input_sha256") == expected:
            work = run / "work"
            try:
                validate_outputs(work, trace=run / "trace.jsonl")
                if task_hashes(work, include_derive=False) == exec_expected:
                    return work, False
            except ValueError:
                continue
    if not recorded_run:
        try:
            validate_outputs(lane)
        except ValueError:
            return None, False
        return lane, True
    return None, False


def reproduce(args, codex, paper):
    approval = paper / APPROVAL
    expected = read_json(approval)["sha256"] if approval.is_file() else None
    if expected is not None and task_hashes(paper) != expected:
        raise ValueError("原论文或任务文件自定稿后已变动，请复核并重新定稿。")
    lane = paper / "reproduction_agent"
    if not args.force and not args.replace:
        existing, legacy = previous_output(lane, expected)
        if existing:
            print(f"跳过已有复现：{existing}")
            if legacy:
                print("该交付没有可关联的脚本运行记录。如需新轨迹，定稿后使用 --force。")
            return False
    if expected is None:
        raise ValueError("任务尚未定稿，请先运行 design_tasks --approve。")
    codex = find_codex(codex)
    exec_expected = execution_hashes(expected)
    run, work = new_run(lane, paper, include_tasks=True, include_derive=False)
    if task_hashes(work, include_derive=False) != exec_expected or (work / "task_derive.md").exists():
        raise ValueError("任务文件在复制期间发生变化，请重新运行。")
    for name in OUTPUTS:
        (work / name).mkdir()
    run_codex(args, codex, run, work, input_hashes=expected, experiment=True)
    if task_hashes(work, include_derive=False) != exec_expected or (work / "task_derive.md").exists():
        raise ValueError("Agent 改动了已定稿的输入文件，请检查运行目录。")
    validate_outputs(work, trace=run / "trace.jsonl")
    existing_items = [name for name in (*OUTPUTS, "trace.jsonl", "judge.md") if (lane / name).exists()]
    if existing_items:
        if not args.replace:
            print(f"已保留原交付。新产物：{work}；轨迹：{run / 'trace.jsonl'}")
            return
        archives = lane / "archived"
        archives.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ-")
        archive_dir = mkdtemp(prefix=f"archive-{stamp}", dir=archives)
        for name in existing_items:
            shutil.move(str(lane / name), f"{archive_dir}/{name}")
        print(f"已归档旧交付至：{archive_dir}")
    for name in OUTPUTS:
        shutil.copytree(work / name, lane / name)
    with (lane / "trace.jsonl").open("xb") as target, (run / "trace.jsonl").open("rb") as source:
        shutil.copyfileobj(source, target)
    print(f"交付产物：{lane}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_selection(parser)
    add_agent_options(parser, "agent_prompt.md", 5400)
    rerun = parser.add_mutually_exclusive_group()
    rerun.add_argument("--force", action="store_true", help="重新运行已有结果的论文，保留原产物")
    rerun.add_argument("--replace", action="store_true", help="重新运行并将已有交付归档到 archived/ 后替换为新产物")
    args = parser.parse_args()
    return run_batch(args, lambda _, paper: reproduce(args, args.codex, paper))


if __name__ == "__main__":
    raise SystemExit(entry(main))
