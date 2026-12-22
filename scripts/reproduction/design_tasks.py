"""Generate draft task files with Codex, or freeze reviewed files."""

import argparse
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from ._common import (
    DRAFT, TASK_FILES, add_agent_options, add_selection, entry, find_codex, new_run,
    read_json, run_batch, run_codex, sha256, task_hashes, write_json,
)


MARKER = f"<!-- {DRAFT} -->\n\n"
APPROVAL = "task_approval.json"


def approve(paper):
    hashes = task_hashes(paper, allow_draft=True)
    reviewed = {}
    for name in TASK_FILES:
        contents = (paper / name).read_text(encoding="utf-8-sig")
        text = contents.removeprefix(MARKER)
        if not text.strip() or DRAFT in text:
            raise ValueError(f"{name} 仍有未处理的草稿标记或正文为空。")
        if contents != text:
            reviewed[name] = text
    approval = paper / APPROVAL
    if not reviewed and approval.is_file() and read_json(approval).get("sha256") == hashes:
        print(f"跳过已有定稿：{approval}")
        return False
    with TemporaryDirectory(dir=paper, prefix=".review-") as temp:
        stage = Path(temp)
        for name, contents in reviewed.items():
            (stage / name).write_text(contents, encoding="utf-8")
            (stage / name).replace(paper / name)
        write_json(stage / APPROVAL, {"approved_at": datetime.now(timezone.utc).isoformat(),
                                      "sha256": task_hashes(paper)})
        (stage / APPROVAL).replace(approval)
    print(f"已定稿：{approval}")


def design(args, codex, paper):
    if all((paper / name).is_file() for name in TASK_FILES):
        print("已有任务文件，已保留。审核后可用 --approve 定稿。")
        return False
    if any((paper / name).exists() for name in TASK_FILES):
        raise ValueError("只有一份任务文件，请先补全或移走旧草稿。")
    codex = find_codex(codex)
    run, work = new_run(paper / "task_design", paper)
    run_codex(args, codex, run, work, input_hashes={"paper.pdf": sha256(work / "paper.pdf")})
    task_hashes(work)
    if any((work / name).is_symlink() for name in TASK_FILES):
        raise ValueError("Codex 生成的任务文件必须是普通文件。")
    if any((paper / name).exists() for name in TASK_FILES):
        raise ValueError(f"任务文件在运行期间已创建，草稿已留在 {work}。")
    for name in TASK_FILES:
        contents = (work / name).read_text(encoding="utf-8-sig")
        with (paper / name).open("x", encoding="utf-8") as output:
            output.write(MARKER + contents)
    print(f"草稿：{paper / 'task.md'}、{paper / 'task_derive.md'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_selection(parser)
    add_agent_options(parser, "task_prompt.md", 900)
    parser.add_argument("--approve", action="store_true", help="将已人工审核的任务文件定稿并记录哈希")
    args = parser.parse_args()
    if args.approve:
        return run_batch(args, lambda _, paper: approve(paper))
    return run_batch(args, lambda _, paper: design(args, args.codex, paper))


if __name__ == "__main__":
    raise SystemExit(entry(main))
