"""Run Codex on approved paper tasks and collect isolated attempts."""

import argparse
import shutil

from ._common import (
    add_agent_options, add_selection, entry, find_codex, new_run, read_json,
    run_batch, run_codex, task_hashes,
)
from .design_tasks import APPROVAL


OUTPUTS = ("env", "src", "results", "judge.md")


def validate_outputs(work):
    for name in ("env/Dockerfile", "env/README.md", "judge.md"):
        path = work / name
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"缺少复现产物 {name}。")
    for name in ("src", "results"):
        if not any(path.is_file() and path.stat().st_size for path in (work / name).rglob("*")):
            raise ValueError(f"缺少 {name}/ 下的复现产物。")
    for name in OUTPUTS:
        path = work / name
        if path.is_symlink() or any(item.is_symlink() for item in path.rglob("*")):
            raise ValueError(f"{name} 含符号链接，产物已保留在本次运行目录。")


def has_outputs(directory):
    try:
        validate_outputs(directory)
    except ValueError:
        return False
    return True


def previous_output(lane, expected):
    recorded_run = False
    for run in (lane / "runs").glob("run-*"):
        record_path = run / "run.json"
        if not record_path.is_file():
            continue
        record = read_json(record_path)
        work = run / "work"
        trace = run / "trace.jsonl"
        if (record.get("return_code") != 0 or not trace.is_file() or
                not trace.stat().st_size or not has_outputs(work)):
            continue
        recorded_run = True
        if expected is not None and record.get("input_sha256") == expected:
            try:
                if task_hashes(work) == expected:
                    return work, False
            except ValueError:
                continue
    if not recorded_run and has_outputs(lane):
        return lane, True
    return None, False


def reproduce(args, codex, paper):
    approval = paper / APPROVAL
    expected = read_json(approval)["sha256"] if approval.is_file() else None
    if expected is not None and task_hashes(paper) != expected:
        raise ValueError("原论文或任务文件自定稿后已变动，请复核并重新定稿。")
    lane = paper / "reproduction_agent"
    if not args.force:
        existing, legacy = previous_output(lane, expected)
        if existing:
            print(f"跳过已有复现：{existing}")
            if legacy:
                print("该交付没有可关联的脚本运行记录。如需新轨迹，定稿后使用 --force。")
            return False
    if expected is None:
        raise ValueError("任务尚未定稿，请先运行 design_tasks --approve。")
    codex = find_codex(codex)
    run, work = new_run(lane, paper, include_tasks=True)
    if task_hashes(work) != expected:
        raise ValueError("任务文件在复制期间发生变化，请重新运行。")
    for name in ("env", "src", "results"):
        (work / name).mkdir()
    run_codex(args, codex, run, work, input_hashes=expected)
    if task_hashes(work) != expected:
        raise ValueError("Agent 改动了已定稿的输入文件，请检查运行目录。")
    validate_outputs(work)
    if any((lane / name).exists() for name in (*OUTPUTS, "trace.jsonl")):
        print(f"已保留原交付。新产物：{work}；轨迹：{run / 'trace.jsonl'}")
        return
    for name in OUTPUTS:
        source = work / name
        if source.is_dir():
            shutil.copytree(source, lane / name)
        else:
            with (lane / name).open("xb") as target, source.open("rb") as output:
                shutil.copyfileobj(output, target)
    with (lane / "trace.jsonl").open("xb") as target, (run / "trace.jsonl").open("rb") as source:
        shutil.copyfileobj(source, target)
    print(f"交付产物：{lane}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_selection(parser)
    add_agent_options(parser, "agent_prompt.md", 1800)
    parser.add_argument("--force", action="store_true", help="重新运行已有结果的论文，保留原产物")
    args = parser.parse_args()
    return run_batch(args, lambda _, paper: reproduce(args, args.codex, paper))


if __name__ == "__main__":
    raise SystemExit(entry(main))
