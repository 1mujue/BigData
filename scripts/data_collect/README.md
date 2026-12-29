# 论文采集、检索与筛选

## 前三阶段复跑指南

从项目根目录执行。只核对已交付的筛选结果可直接走下面的路径 A。重建索引、重新检索或重新调用模型请走路径 B。公开[论文库](https://huggingface.co/datasets/bigdata-course-team/cs-paper-library)不含 500 篇全文，也不含完整向量缓存。

### 路径 A　核对 500 篇候选和 60 篇入选论文

使用 Bash、curl 和 Python 3，无需 Docker、模型密钥或下载全库。以下地址固定在期末快照，文件保存到独立目录。

```bash
base=https://huggingface.co/datasets/bigdata-course-team/cs-paper-library/resolve/6e8df24f3052a4914b3bf9d89ce1d9d533ca9852
mkdir -p data/course-library
for file in selected-500.jsonl screening-scores-500.jsonl screening-topics.json selection.json ranked.jsonl; do
  curl -fL --retry 3 "$base/$file" -o "data/course-library/$file" || break
done
python - <<'PY'
from pathlib import Path
import json
base = Path("data/course-library")
def read(name):
    with (base / name).open(encoding="utf-8") as f:
        if name.endswith(".json"):
            return json.load(f)
        return [json.loads(line) for line in f if line.strip()]
short = read("selected-500.jsonl")
scores = read("screening-scores-500.jsonl")
topics = read("screening-topics.json")
chosen = read("selection.json")
ranked = read("ranked.jsonl")
ids = {row["paper_id"] for row in short}
keys = {row["topic_id"] for row in topics}
assert len(short) == len(ids) == 500 and len(keys) == len(topics) == 14
assert len(scores) == 7000
assert {(row["paper_id"], row["topic_id"]) for row in scores} == {(i, k) for i in ids for k in keys}
order = [row["paper_id"] for row in chosen]
assert len(order) == len(set(order)) == 60 and set(order) <= ids
assert order == [row["paper_id"] for row in ranked]
print("500 篇，14 个主题，7000 条分数，60 篇入选。编号与排序一致。")
PY
```

检查通过说明归档文件之间的 ID、数量和顺序一致。主题分数只覆盖入选粗筛的 500 篇，不能仅据此重算全部 72,313 篇的名次。`selection.json` 给出选择理由，`ranked.jsonl` 提供精筛评分和证据。按当前固定版本的行号从 1 起查[逐篇复现目录](https://huggingface.co/datasets/bigdata-course-team/cs-paper-reproduction/blob/main/submission/papers.md)。重新筛选后请按 ID 和标题关联。

### 路径 B　重建语料、索引并重新筛选

1. 按[项目环境说明](../../README.md#环境配置)安装依赖，先执行本文的[服务启动步骤](#启动-hdfs-和-elasticsearch)。仅全新空卷需要初始化。使用已有快照时跳过在线采集。
2. 下载并解压快照。解压后从 `corpus-72313/` 读取书目和清单，校验行数后交给 Spark 建表。

```bash
mkdir -p data/course-library
curl -fL --retry 3 https://huggingface.co/datasets/bigdata-course-team/cs-paper-library/resolve/6e8df24f3052a4914b3bf9d89ce1d9d533ca9852/corpus-72313.zip -o data/course-library/corpus.zip
python -m zipfile -e data/course-library/corpus.zip data/course-library/snapshot
snapshot=data/course-library/snapshot/corpus-72313
test -f "$snapshot/manifest.json" && python -c 'import sys; assert sum(bool(line.strip()) for line in open(sys.argv[1], "rb")) == 72313' "$snapshot/papers.jsonl" &&
  python -m scripts.data_collect build-corpus "$snapshot"
```

3. [建索引与粗筛](#建索引与粗筛)时将示例中的 `data/corpus/example` 换成 `"$snapshot"`，先配置嵌入服务。可先用文末的 `verify_pipeline.sh` 做单篇流程验证，参数同样换为实际快照目录。它仍需运行中的 HDFS、Elasticsearch、可用的嵌入服务或缓存，及可下载的论文。
4. 按下文收集 PDF，再把实际运行目录替换到 `fine-screen prepare-inputs` 的 `--pdf-run`。公开的 500 篇名单是书目子集，不能直接替代含配置、摘要等文件的完整粗筛运行目录。精筛还需配置阅读模型，导出前由组员确定入选理由。
5. 各阶段分别检查建表覆盖统计、粗筛 `summary.json`、PDF 入库日志和精筛导出结果。仓库的来源、检索配置和读者配置都是示例。默认每主题取 200 篇，不能保证重跑仍得到同一批 500 篇。历史结果按路径 A 核查。

### 本地自检

安装依赖后可先不启动外部服务。未启用 Elasticsearch 集成测试时，相关检查会跳过。

```bash
python -m unittest discover -s tests -p 'test_collect*.py'
python -m unittest discover -s tests -p 'test_retrieval.py'
python -m unittest discover -s tests -p 'test_fine*.py'
```

先按[仓库环境配置](../../README.md#环境配置)安装依赖，再[启动 HDFS 和 Elasticsearch](#启动-hdfs-和-elasticsearch)。以下命令均在仓库根目录执行。

## 准备候选语料

语料快照包含 `papers.jsonl` 和 `manifest.json`，数据文件不随 Git 分发。已有快照时，直接把目录传给 `build-corpus`。自行采集时，先在[来源配置](config/venues.json)中选择会议或期刊的官方目录、栏目和年度出版映射，再运行 `collect`。例如：

```bash
python -m scripts.data_collect collect \
  --config scripts/data_collect/config/venues.json --sources ACL ICLR ICML \
  --years 2024 2025 --output data/corpus/example
python -m scripts.data_collect build-corpus data/corpus/example
```

`--sources` 省略时使用所给配置中的全部来源；`--years` 指定年份，`--limit-per-source` 可对每个来源年份采样。使用 CVF 平台的会议以 `proceedings_url` 指定论文集，采集和 PDF 镜像共用这个地址；采用摘要页索引的镜像可配置 `abstract_index_url`。DBLP 等补充来源只为候选论文补充书目信息。缺 DOI、摘要或 PDF 均不影响进入候选库。

更新时用 `--previous 快照目录` 指定已有语料，并写入新的输出目录。完整采集会替换所选会议年份分区；采样保留未采到的论文，未请求的分区保持原样。论文由稳定的 `paper_id` 标识，补 DOI 不改变其身份。采集失败时查看清单的 `collection_status`、`partitions` 和论文的 `errors`；命令以非零状态退出。可用 `--refresh` 跳过采集缓存。

`build-corpus` 在 HDFS 的 `/papers/corpora/<snapshot_id>/` 保存快照，使用 Spark 校验行数、标识和必填字段，并生成 Parquet 表与覆盖统计。

## 建索引与粗筛

[筛选配置](config/screening.json)是一份可编辑的任务示例。建索引只需要其中的 `embedding`；自由搜索还可指定 BM25 字段权重 `fields` 和融合参数 `rrf_k`；批量粗筛使用 `topics` 与每主题选取数 `per_topic`。这些设置可以放在同一份 JSON 中。

```bash
python -m scripts.data_collect index-corpus data/corpus/example \
  --profile scripts/data_collect/config/screening.json
python -m scripts.data_collect screen \
  --profile scripts/data_collect/config/screening.json --output data/screening/example
```

嵌入输入为标题和摘要。服务地址、模型、维度与输入文本决定缓存键；相同文本可复用 `data/embeddings/cache.sqlite3` 中的向量。建立索引后，`papers-current` 默认指向该索引。试验其他快照可传 `--no-activate`，然后用输出中的具体索引名运行 `screen --index` 或 `search --index`。

Elasticsearch 对标题、摘要和关键词计算 BM25，并对检索范围内的文档向量计算精确余弦相似度。一个主题有多条查询描述时取最高余弦。应用按 RRF 合并两路排名：每路贡献 `1/(k+rank)`，未命中 BM25 的论文只贡献向量分数；并列时按向量相似度和论文 ID 排序。每个主题取前 N 篇，最后按论文 ID 合并。可用 `--venues`、`--years` 限定范围，用 `--per-topic N` 指定选取数量。

`scores.jsonl` 保存逐篇逐主题的分数和排名，`selected.jsonl` 保存入选论文及其主题依据。`configuration.json` 和 `summary.json` 记录运行配置、语料快照和运行标识。HDFS 保存运行文件和分数表；ES 的 `paper-screening-runs` 与 `paper-screening-results` 可用于查询已完成的运行和入选记录。

## 在全库或入选范围内搜索

```bash
python -m scripts.data_collect search --profile scripts/data_collect/config/screening.json \
  --text 'program repair using execution feedback' --top 20
python -m scripts.data_collect search --profile scripts/data_collect/config/screening.json \
  --text 'program repair using execution feedback' --run-id RUN_ID
```

`RUN_ID` 取自筛选结果的 `summary.json`。指定运行时，搜索使用其语料索引，仅对入选论文按新查询评分；筛选记录保持不变。查询嵌入模型须与索引一致。

## 入选论文 PDF

```bash
python -m scripts.data_collect collect-pdfs --selection data/screening/example
```

命令校验已完成运行的清单及哈希，只下载该运行入选的论文。默认从[来源配置](config/venues.json)查找平台入口，也可用 `--config` 指定其他配置。依次尝试官方来源、OpenAlex、Researchr 和 Firecrawl。用 `--max-searches` 限制 Firecrawl 新搜索次数，`--workers` 和 `--venue-workers` 调整下载与会议年份组并发。

本地日志保存在 `data/pdf_ingest/`，PDF 默认写入 HDFS 的 `/papers/selected/`。同一输出目录可续跑，也可接收另一份粗筛结果：已入库文件经核对后复用，文件保留首次准入的运行标识，各次清单存于 `runs/<run_id>/`。下载失败记录原因，不改变入选名单。

`extract-pages PDF OUTPUT` 提取物理页码和正文，`index-pages INPUT_URI PAPER_ID` 将页文本写入 ES，支持 `--es-url`。单篇下载诊断使用 `download-pdf`，独立书目查询使用 `query-bibliography`。运行 `python -m scripts.data_collect 命令名 --help` 查看参数。

## 论文精筛

精筛根据论文原文和复现条件逐篇形成结构化判断。Codex 和 API 使用同一套[选题标准](fine_screening/docs/standard.md)、[四维评分](config/fine_screening_rubric.json)与[记录格式](fine_screening/docs/records.md)。运行 `python -m scripts.data_collect fine-screen rubric` 查看评分表。

### 准备论文与批次配置

先完成[粗筛与 PDF 入库](#入选论文-pdf)。将粗筛目录和对应的 PDF 入库运行目录传给准备命令：

```bash
python -m scripts.data_collect fine-screen prepare-inputs \
  --selection data/screening/example \
  --pdf-run data/pdf_ingest/runs/RUN_ID \
  --output data/fine_screening/papers.jsonl
```

命令按 `paper_id` 合并两份名单，从 HDFS 读取已入库 PDF，保存其来源和带页码的正文。没有可读正文的论文保留元数据，并在命令结果中列出原因。出版目录已标记正式发表的论文保留该资格，其余标为待核对。也可以依照[输入格式](fine_screening/docs/records.md#论文输入)自行提供 JSONL，例如需要附上作者仓库材料或补充来源资格时。

每次运行传入一份批次 JSON，指定 `id`、`scope`、`max_concurrency`、`require_no_new_training` 和 `exclude_benchmark_primary`。在 `scope` 中写清研究方向和可用资源，两项布尔值分别决定是否排除需要新增参数训练的复现目标和以新 Benchmark 为主要贡献的论文。程序用同一份配置生成提示词并校验入选资格。

```json
{
  "id": "software-engineering",
  "scope": "软件工程论文。实验应能在课程提供的计算资源内完成。",
  "max_concurrency": 2,
  "require_no_new_training": false,
  "exclude_benchmark_primary": false
}
```

另建一份读者 JSON。用 `--reader codex` 或 `--reader api` 选其中一项，填写所用服务支持的模型和推理强度。API 的 `provider` 可选 `openai` 或 `deepseek`，`key_env` 是持有密钥的环境变量名。以下示例中的模型名和推理强度需按所选服务填写。

```json
{
  "codex": {"model": "CODEX_MODEL", "effort": "high"},
  "api": {
    "provider": "openai",
    "base_url": "https://api.openai.com/v1",
    "model": "API_MODEL",
    "effort": "high",
    "key_env": "OPENAI_API_KEY"
  }
}
```

### 逐篇运行

```bash
python -m scripts.data_collect fine-screen prepare --stage detail --reader codex \
  --batch batch.json --readers readers.json --input data/fine_screening/papers.jsonl \
  --out data/fine_screening/run
python -m scripts.data_collect fine-screen run --run data/fine_screening/run \
  --auth-file "$HOME/.codex/auth.json"
```

Codex 每篇启动一个独立的 `codex exec`，读取提供的正文和作者材料，需要时补查公开来源。API 运行用 `--reader api` 准备，执行时通过环境变量或 `--env-file` 提供密钥。API 默认使用输入里的材料，每篇每次执行提交一次评分请求。需要 API 主动查找资料时，可显式设置 `"detail_sources": "web"`，该模式会在评分前联网研究和补取材料，OpenAI 读者也会在引文校验失败时尝试重新摘录。

只用标题、摘要和标签安排阅读优先级时，将 `--stage` 设为 `triage`。预读可单独使用。精读可以直接从已有候选和正文开始。每篇成功收取后保留结果、引文和来源信息。重复启动同一运行时，程序跳过已有的有效记录，继续处理其余论文。

### 收取、分析与导出

```bash
python -m scripts.data_collect fine-screen check --run data/fine_screening/run
python -m scripts.data_collect fine-screen collect --run data/fine_screening/run \
  --out data/fine_screening/results
python -m scripts.data_collect fine-screen analyze --run data/fine_screening/run \
  --out data/fine_screening/analysis
```

`collect` 输出逐篇判断、排序和待补查记录。`analyze` 使用 Spark SQL 对可推荐论文排序，并按档次、来源年份、模型、数据集等统计，输出 Parquet 和查询结果。运行 Spark 时使用项目的 Python 环境和 OpenJDK 17，Python driver 与 worker 应使用同一解释器。

最终选择由调用者给出。选择文件是 JSON 数组，每项含 `paper_id` 和选择理由 `reason`。以下命令导出合格记录、名单和 Markdown。引文校验确认片段出现在登记的来源里，关键结论需要结合原文抽查。

```bash
python -m scripts.data_collect fine-screen export --run data/fine_screening/run \
  --selection selection.json --out data/fine_screening/recommendations
```

## 凭据与网络

进程环境或仓库根目录的 `.env` 可设置 `EMBEDDING_API_KEY`、`FIRECRAWL_API_KEY` 和 `FIRECRAWL_BASE_URL`。还可传 `--env-file PATH` 补充未设置的变量。ES 服务启用 API 密钥认证时设置 `ELASTICSEARCH_API_KEY`。嵌入缓存未命中时需要嵌入服务密钥；Firecrawl 用于元数据和 PDF 的补充获取。外部请求使用配置的代理，本地服务建议在 `NO_PROXY` 中列出 `127.0.0.1,localhost`。

## 启动 HDFS 和 Elasticsearch

从 **项目根目录** 运行。HDFS 由一个 NameNode 和一个 DataNode 组成，Elasticsearch 使用单节点 Docker 配置。各服务的数据保存在 Docker 命名卷中。

### 首次初始化空 HDFS 卷

以下两次 `chown` 将卷根目录交给镜像内的 `hadoop` 用户，`namenode -format` 在空卷上初始化元数据。**已有 HDFS 数据的环境直接使用下一节的启动命令。**

```bash
docker compose -f scripts/data_collect/docker/compose.yaml config -q

docker compose -f scripts/data_collect/docker/compose.yaml run --rm --no-deps \
  --user root --entrypoint chown namenode hadoop /data
docker compose -f scripts/data_collect/docker/compose.yaml run --rm --no-deps \
  --user root --entrypoint chown datanode hadoop /data
docker compose -f scripts/data_collect/docker/compose.yaml run --rm --no-deps \
  namenode hdfs namenode -format -nonInteractive
```

### 启动和检查服务

```bash
docker compose -f scripts/data_collect/docker/compose.yaml up -d namenode datanode
docker compose -f scripts/data_collect/docker/compose.yaml exec -T --interactive=false namenode \
  cat /proc/sys/vm/max_map_count
```

Elasticsearch 的 Docker 主机应满足 `vm.max_map_count >= 1048576`。若 Docker Engine 直接运行在 Ubuntu WSL 中，值偏低时在该发行版执行 `sudo sysctl -w vm.max_map_count=1048576`。若使用 Docker Desktop 的 WSL2 后端，在 Docker Desktop 使用的内核环境中按 Elastic 的官方说明调整。 [Elastic Docker 配置](https://www.elastic.co/docs/deploy-manage/deploy/self-managed/install-elasticsearch-docker-prod#set-vm-max-map-count)

```bash
docker compose -f scripts/data_collect/docker/compose.yaml up -d elasticsearch
docker compose -f scripts/data_collect/docker/compose.yaml ps

docker compose -f scripts/data_collect/docker/compose.yaml exec -T --interactive=false namenode \
  hdfs dfsadmin -report

docker compose -f scripts/data_collect/docker/compose.yaml exec -T --interactive=false namenode \
  hdfs dfsadmin -safemode get

curl --fail --silent --show-error http://127.0.0.1:9200/
```

运行验证前，应看到 `Live datanodes (1)`、`Safe mode is OFF` 和 Elasticsearch 的版本响应。容器刚启动时可以稍等再检查。

| 端口 | 用途 |
| --- | --- |
| `8020` | NameNode RPC，供本机 Spark 查询 HDFS |
| `9866` | DataNode 数据块传输 |
| `9870` | NameNode 管理页面 |
| `9200` | Elasticsearch HTTP API |

四个映射都绑定在 `127.0.0.1`。Elasticsearch 关闭认证以便本机课程实验。Docker 命名卷保存已有数据，日常可以用 `docker compose -f scripts/data_collect/docker/compose.yaml stop` 停止服务，再用 `up -d` 启动。

## 验证与开发入口

```bash
BIGDATA_ES_TESTS=1 python -m unittest discover -s tests -v
bash scripts/data_collect/workflows/verify_pipeline.sh \
  data/corpus/example scripts/data_collect/config/screening.json
```

端到端验证对指定快照建表和索引，用首个主题选取一篇，检查全库与入选范围搜索、PDF 入库、页文本和高亮。提供可用的嵌入服务或相应的缓存，并选择含可下载论文的样本。验证使用具体索引，不切换默认检索范围。建表会在指定快照目录记录 `storage.json`，语料按快照写入 HDFS；样本粗筛运行会登记在 ES 中。脚本可接受第三个参数指定环境文件。

| 修改内容 | 位置 |
| --- | --- |
| 官方目录、平台解析与 DBLP 补充 | [collectors/](collectors/) |
| 论文标识、语料快照和 Spark 表 | [corpus.py](corpus.py) |
| 向量、ES 论文索引、粗筛和检索 | [retrieval/](retrieval/) |
| PDF 来源、入库、续跑和页文本 | [pdfs/](pdfs/) |
| 精筛输入、逐篇评估、评分和 Spark 分析 | [fine_screening/](fine_screening/) |
| 来源和筛选任务配置 | [config/](config/) |

## 参考

- [ES dense_vector](https://www.elastic.co/docs/reference/elasticsearch/mapping-reference/dense-vector)
- [ES script_score 与余弦](https://www.elastic.co/docs/reference/query-languages/query-dsl/query-dsl-script-score-query)
- [DBLP SPARQL](https://blog.dblp.org/2024/09/09/introducing-our-public-sparql-query-service/)
- [OpenAlex PDF 链接和版本](https://help.openalex.org/data/locations/)
- [HDFS 命令](https://hadoop.apache.org/docs/r3.5.0/hadoop-project-dist/hadoop-hdfs/HDFSCommands.html)
- [Spark JSON 数据源](https://spark.apache.org/docs/4.2.1/sql-data-sources-json.html)
