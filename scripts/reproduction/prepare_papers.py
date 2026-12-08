"""Store selected paper PDFs in HDFS and prepare local delivery directories."""

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from scripts.data_collect.storage import HdfsStore
from ._common import (
    MANIFEST, add_selection, entry, has_pdf, positive_int, read_json, run_batch, sha256, write_json,
)


def load_manifest(path):
    if not path.is_file():
        raise ValueError(f"找不到论文清单 {path}，请先下载 reproduction-materials-60.jsonl 或传入 --manifest。")
    papers = {}
    with path.open(encoding="utf-8-sig") as source:
        for line in source:
            if not line.strip():
                continue
            row = json.loads(line)
            rank = row["rank"]
            if type(rank) is not int or not 1 <= rank <= 60 or rank in papers:
                raise ValueError(f"论文清单含无效或重复的序号：{rank}")
            if not re.fullmatch(r"[0-9a-f]{64}", row["paper_id"]) or not row["title"]:
                raise ValueError(f"第 {rank} 篇的论文 ID 或标题无效。")
            papers[rank] = row
    return papers


def validate_pdf(path, expected):
    if not has_pdf(path):
        raise ValueError("文件缺失或没有 PDF 文件头。")
    digest = sha256(path)
    if expected and digest != expected:
        raise ValueError("PDF 的 SHA-256 与清单中固定的版本不同。")
    return digest


def get_pdf(row, candidate, expected, timeout):
    errors = []
    urls = dict.fromkeys(filter(None, (row.get("pdf_source_url"), *(row.get("paper_urls") or []))))
    for url in urls:
        try:
            if urlsplit(url).scheme not in ("http", "https"):
                raise ValueError("仅支持 HTTP(S) 下载。")
            request = Request(url, headers={"User-Agent": "BigData-course-reproduction/1.0"})
            with urlopen(request, timeout=timeout) as response, candidate.open("wb") as target:
                shutil.copyfileobj(response, target)
            return validate_pdf(candidate, expected), url
        except (OSError, ValueError) as error:
            errors.append(f"{url} ({error})")
    raise ValueError("没有可用的公开 PDF。用 --pdf-dir 提供同版本文件。"
                     + (f" 尝试结果：{'；'.join(errors)}" if errors else ""))


def prepare(args, store, stored, row, paper):
    paper_id = row["paper_id"]
    remote_dir = "/papers/selected/pdfs"
    remote = f"{remote_dir}/{paper_id}.pdf"
    local = paper / "paper.pdf"
    metadata = paper / "paper.json"
    info = read_json(metadata) if metadata.is_file() else {}
    if (info.get("paper_id", paper_id) != paper_id or
            info.get("title", row["title"]) != row["title"]):
        raise ValueError("现有交付目录属于另一篇论文。")
    expected = row.get("pdf_sha256")
    local_hash = validate_pdf(local, expected) if local.exists() else None
    already_stored = remote in stored
    paper.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=paper, prefix=".pdf-") as temp:
        staged = Path(temp) / "paper.pdf"
        pdf_source = info.get("pdf_source_url") or row.get("pdf_source_url")
        if already_stored:
            staged.write_bytes(store.dfs("-cat", remote, decode=False))
            digest = validate_pdf(staged, expected)
            if local_hash and local_hash != digest:
                raise ValueError("交付目录与 HDFS 中的 PDF 不一致，请先确认版本。")
            source = "HDFS"
        else:
            candidates = [local]
            if args.pdf_dir:
                candidates.extend((args.pdf_dir / f"paper-{row['rank']}.pdf",
                                   args.pdf_dir / f"{paper_id}.pdf"))
            cached = next((path for path in candidates if path.is_file()), None)
            if cached:
                shutil.copyfile(cached, staged)
                digest = validate_pdf(staged, expected)
                source = str(cached)
            else:
                digest, pdf_source = get_pdf(row, staged, expected, args.timeout)
                source = pdf_source
            with staged.open("rb") as input_file:
                store.dfs("-put", "-", remote, input_file=input_file)
            if int(store.dfs("-stat", "%b", remote).strip()) != staged.stat().st_size:
                raise OSError("HDFS 上传后的文件长度不一致。")
            stored.add(remote)
        if not local.exists():
            staged.replace(local)
    updated = {**info, **row, "pdf_status": "stored", "hdfs_path": remote,
               "pdf_source_url": pdf_source, "pdf_sha256": digest, "pdf_reason": None}
    if updated != info:
        write_json(metadata, updated)
    needs_repo_link = row.get("implementation") and not any(
        (paper / name).exists() for name in ("repo.md", "repo")
    )
    if needs_repo_link:
        (paper / "repo.md").write_text(row["implementation"] + "\n", encoding="utf-8")
    human = paper / "reproduction_human"
    missing_dirs = [human / name for name in ("env", "src", "results") if not (human / name).is_dir()]
    for directory in missing_dirs:
        directory.mkdir(parents=True, exist_ok=True)
    if local_hash and already_stored and updated == info and not needs_repo_link and not missing_dirs:
        print(f"跳过已准备的论文：{paper}（本地与 HDFS 的 PDF 已校验）")
        return False
    print(f"PDF 来源：{source}；HDFS：{remote}；交付：{paper}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_selection(parser)
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    parser.add_argument("--pdf-dir", type=Path, help="已有 PDF 的目录，按 paper-序号.pdf 或论文 ID.pdf 命名")
    parser.add_argument("--timeout", type=positive_int, default=45, help="HTTP 下载的连接与读取超时秒数")
    args = parser.parse_args()
    papers = load_manifest(args.manifest)
    store = HdfsStore()
    try:
        store.dfs("-mkdir", "-p", "/papers/selected/pdfs")
        stored = set(store.sizes("/papers/selected/pdfs"))
    except (OSError, subprocess.CalledProcessError) as error:
        detail = getattr(error, "stderr", None)
        reason = detail.decode(errors="replace").strip() if detail else str(error)
        raise ValueError(f"无法连接 Docker/HDFS：{reason}") from error
    return run_batch(args, lambda number, paper: prepare(args, store, stored, papers[number], paper))


if __name__ == "__main__":
    raise SystemExit(entry(main))
