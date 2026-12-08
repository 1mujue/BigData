# 论文复现

在仓库根目录用 Python 3.13 运行。Windows 用户在 WSL Ubuntu 中执行。脚本只用 Python 标准库，实验依赖按论文配置。

```bash
cd /mnt/d/Coding/Repositories/BigData  # WSL 示例，请按实际路径修改
source ~/venvs/bigdata/bin/activate  # 如果使用这个虚拟环境
papers='1,4-17,19,20,21-22,60'
```

`papers` 使用团队清单的序号（1–60），支持逗号、闭区间和重复项。重复项只处理一次，按首次出现顺序运行。初次试跑建议先把 `papers` 设为 `41`。每个批量命令继续处理其余论文，最后汇总失败序号并返回非零状态。可以只传失败的序号重试。三个批量入口均支持 `--output`，切换交付根目录时三条命令应使用同一个值。

## 1. 准备论文和 HDFS

将团队共享的 `reproduction-materials-60.jsonl` 放到 `data/imports/cs-paper-library/`，或用 `--manifest` 指定文件。清单来源是 [团队论文库](https://huggingface.co/datasets/kmsgk/cs-paper-library)。全量语料 ZIP 与这一步无关。

先启动 Docker，首次初始化 HDFS 卷见[论文库文档](../data_collect/README.md#启动-hdfs-和-elasticsearch)。已有卷直接启动所需的 HDFS 服务：

```bash
docker compose -f scripts/data_collect/docker/compose.yaml up -d namenode datanode
python -m scripts.reproduction.prepare_papers "$papers"
```

脚本先复用 HDFS 的 `/papers/selected/pdfs/<paper_id>.pdf`，缺失时使用已有本地 PDF 或尝试清单中的公开链接，并将下载的文件写入 HDFS。清单有 SHA-256 时校验固定版本。如果公开链接打不开，可用合法获取的同版本 PDF 并传入 `--pdf-dir 路径`，文件名用 `paper-24.pdf` 或 `<paper_id>.pdf`。本地与 HDFS 版本冲突时会报错，请先确认版本。

本地和 HDFS 均已备齐时，重跑只校验 PDF、补全缺失的交付信息。两份任务文件已有时，生成步骤跳过。已定稿文件未变更时，`--approve` 保留原来的定稿记录。

本地生成 `reproduction/paper-N/paper.pdf`、`paper.json`、作者仓库链接 `repo.md`（有链接时）和人工路线目录。数据集、模型链接保存在 `paper.json`，定稿时决定是否需要下载。需要离线代码或数据时，可将作者代码放在 `repo/`，小规模共享输入放在 `materials/`。两条路线可使用这些共同材料，Codex 每次运行会复制这两个目录。此步骤无需 Elasticsearch、Spark 或嵌入 API。

## 2. 安装并登录 Codex CLI

```bash
python -m scripts.reproduction.install_codex --login
```

已安装时复用，更新用 `--upgrade`。浏览器回调不便时可用 `--device-auth`，按终端提示完成登录。安装脚本下载并执行官方安装器，登录在当前终端单独进行。 [Codex CLI 官方说明](https://learn.chatgpt.com/docs/codex/cli)

WSL NAT 下需要通过 Windows Clash 时，可在当前 Ubuntu 终端设置代理。下面的 `7897` 换成你的 Clash HTTP 或混合端口。

```bash
proxy_host=$(ip -4 route show default | awk 'NR == 1 {print $3}')
export http_proxy="http://$proxy_host:7897"
export https_proxy="$http_proxy" HTTP_PROXY="$http_proxy" HTTPS_PROXY="$http_proxy"
export no_proxy="localhost,127.0.0.1,::1" NO_PROXY="localhost,127.0.0.1,::1"
```

安装、任务设计和 Agent 运行也接受 `--proxy URL`，仅用于该次命令启动的进程。论文下载使用当前终端的代理环境变量。

## 3. 生成任务并人工定稿

```bash
python -m scripts.reproduction.design_tasks "$papers"
# 审查并编辑每篇论文的 task.md 和 task_derive.md 后执行
python -m scripts.reproduction.design_tasks "$papers" --approve
```

生成阶段按[任务设计提示词](task_prompt.md)为每篇论文只选一个最小实验，优先单机 CPU、零或少量下载、固定用例。检查原文定位、允许材料、评估项与分值、证据要求、通过阈值和资源预算。已有任务文件会保留，第 41 篇可以直接审核后定稿。若要重写已有草稿，先移走两份旧草稿，保留需要的版本。

`--approve` 记录人工确认，移除脚本添加的草稿标记，并把两份任务和原论文的 SHA-256 写入 `task_approval.json`。已有定稿文件改动后需重新评审并定稿。人工和 Agent 都使用同一版本。

## 4. 批量执行 Agent 复现

```bash
python -m scripts.reproduction.run_agent "$papers" --timeout 1800
```

设计和复现均支持 `--model`、`--timeout`（每篇秒数）、`--codex` 和 `--prompt`。模板可用 `${paper_title}`、`${paper_dir}`、`${task_path}`、`${derive_path}`、`${pdf_path}` 和 `${output_dir}`，字面量美元符号写成 `$$`。默认用 Codex 的 `workspace-write`，批处理期间不会交互申请提权。实验需要 Docker、额外网络或人工授权时，应按任务准备环境；受阻时查看轨迹与 stderr。

每次调用有独立的 `runs/run-…/`，位于 `task_design/` 或 `reproduction_agent/` 下，包含实际提示词 `prompt.md`、CLI 事件 `trace.jsonl`、`stderr.log`、`run.json` 及本次工作目录 `work/`。Agent 的输入是原论文和材料信息的副本，以及本次定稿任务；工作目录不会预填人工结果或以往复现结果。若课程要求严格阻止跨路线读取，分别在仅有共同材料的独立环境执行。

默认跳过同一已定稿版本下有完整产物和轨迹的运行。第 41 篇这类已有代码、环境、原始结果和评分的旧交付也会跳过，并提示没有可关联的脚本轨迹。需要为旧交付补做正式运行，或有意重跑，可先定稿再传 `--force`。只有部分产物的论文会继续尝试。

首次产物齐备且交付目录没有现有产物时，脚本复制 `env/`、`src/`、`results/`、`judge.md` 和 `trace.jsonl` 到 `reproduction_agent/`。已有交付时，新结果留在对应的 `runs/run-…/work/`。提交时从同一次正式运行取代码、环境、评分和轨迹。

人工路线将代码、环境、原始结果、过程记录 `trace.md` 和评分 `judge.md` 留在 `reproduction_human/`。验收两条路线时，按定稿评分表核对证据、时间和成本。Agent 的 `judge.md` 是自评，独立验收需留存判据、证据和最终评分。命令完成代表脚本的文件检查通过，实验结论由验收确认。
