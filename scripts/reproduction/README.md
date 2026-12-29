# 论文复现

前三阶段的书目与筛选证据见[公开论文库](https://huggingface.co/datasets/bigdata-course-team/cs-paper-library)，下载与复查见[论文库说明](../data_collect/README.md)。本页面向第四、五阶段。选定的 60 篇论文及 89 份正式提交见[复现材料库](https://huggingface.co/datasets/bigdata-course-team/cs-paper-reproduction)，按[逐篇索引](https://huggingface.co/datasets/bigdata-course-team/cs-paper-reproduction/blob/main/submission/papers.md)查阅时需要读取权限。

在仓库根目录用 Python 3.13（或 Ubuntu 24.04 自带的 Python 3.12）运行。Windows 用户在 WSL Ubuntu 中执行。脚本只用 Python 标准库，实验依赖按论文配置。先设置要处理的论文序号。

```bash
papers='1,4-17,19,20,21-22,60'
```

`papers` 使用论文清单的序号（1–60），支持逗号、闭区间和重复项。重复项只处理一次，按首次出现顺序运行。初次试跑可以只选一篇。单篇失败后，批量命令继续处理其余论文，最后汇总失败序号并返回非零状态。可以只传失败的序号重试。准备论文、设计与定稿、Agent 复现和独立评审均支持 `--output`。切换交付根目录时，各命令应使用同一个值。

## 1. 准备论文和 HDFS

将团队共享的 `reproduction-materials-60.jsonl` 放到 `data/imports/cs-paper-library/`，或用 `--manifest` 指定文件。清单来源是 [团队论文库](https://huggingface.co/datasets/bigdata-course-team/cs-paper-library)。全量语料 ZIP 与这一步无关。

先启动 Docker，首次初始化 HDFS 卷见[论文库文档](../data_collect/README.md#启动-hdfs-和-elasticsearch)。已有卷直接启动所需的 HDFS 服务：

```bash
docker compose -f scripts/data_collect/docker/compose.yaml up -d namenode datanode
python -m scripts.reproduction.prepare_papers "$papers"
```

脚本先复用 HDFS 的 `/papers/selected/pdfs/<paper_id>.pdf`，缺失时使用已有本地 PDF 或尝试清单中的公开链接，并将下载的文件写入 HDFS。清单有 SHA-256 时校验固定版本。如果公开链接打不开，可用合法获取的同版本 PDF 并传入 `--pdf-dir 路径`，文件名用 `paper-24.pdf` 或 `<paper_id>.pdf`。本地与 HDFS 版本冲突时会报错，请先确认版本。

本地和 HDFS 均已备齐时，重跑只校验 PDF、补全缺失的交付信息。两份任务文件都已存在时，脚本跳过生成步骤。定稿文件内容未变时，重复执行 `--approve` 不会改写定稿记录。

本地生成 `reproduction/paper-N/paper.pdf`、`paper.json`、作者仓库链接 `repo.md`（有链接时）和人工路线目录。数据集、模型链接保存在 `paper.json`，定稿时决定是否需要下载。需要离线代码或数据时，可将作者代码放在 `repo/`，小规模共享输入放在 `materials/`。两条路线可使用这些共同材料，Codex 每次运行会复制这两个目录。此步骤无需 Elasticsearch、Spark 或嵌入 API。

## 2. 安装并登录 Codex CLI

```bash
python -m scripts.reproduction.install_codex --login
```

已安装时复用，更新用 `--upgrade`。浏览器回调不便时可用 `--device-auth`，按终端提示完成登录。安装脚本下载并执行官方安装器，登录在当前终端单独进行。 [Codex CLI 官方说明](https://learn.chatgpt.com/docs/codex/cli)

任务设计、Agent 复现和独立评审按以下顺序选择认证方式。

1. 当前终端设置了 `CODEX_API_KEY` 或 `OPENAI_API_KEY` 时，优先使用前者。自定义 Responses 接口可设置 `CODEX_BASE_URL` 或 `OPENAI_BASE_URL`，前者优先。地址中不要包含凭据、查询参数或片段。
2. 没有 API 密钥时，脚本从 `CODEX_HOME` 指定的目录或 Codex 默认配置目录复制 `auth.json` 到临时目录。仅保存在系统钥匙串中的登录态无法通过这种方式传递。

WSL NAT 下需要通过 Windows Clash 时，可在当前 Ubuntu 终端设置代理。下面的 `7897` 换成你的 Clash HTTP 或混合端口。

```bash
proxy_host=$(ip -4 route show default | awk 'NR == 1 {print $3}')
export http_proxy="http://$proxy_host:7897"
export https_proxy="$http_proxy" HTTP_PROXY="$http_proxy" HTTPS_PROXY="$http_proxy"
export no_proxy="localhost,127.0.0.1,::1" NO_PROXY="localhost,127.0.0.1,::1"
```

安装、任务设计、Agent 复现和独立评审也接受 `--proxy URL`，仅用于该次命令启动的进程。论文下载使用当前终端的代理环境变量。若终端配置了 `socks5h://` 等部分客户端不支持的 `ALL_PROXY`，运行前建议清除 `ALL_PROXY` 与 `all_proxy`，或通过 `--proxy` 显式指定 HTTP(S) 代理。

### 配置黑盒实验模型（可选）

需要调用黑盒模型时，可在宿主机单独运行 OpenAI 兼容代理。代理使用 `EXPERIMENT_UPSTREAM_BASE_URL` 和 `EXPERIMENT_UPSTREAM_API_KEY` 配置上游接口地址与密钥（也可用 `--upstream-url`、`--key-env` 覆盖；需要角色别名映射时可按 `EXPERIMENT_MODEL_<别名>` 设置，需要估算费用时可设置 `EXPERIMENT_PRICE_INPUT_PER_1M` 与 `EXPERIMENT_PRICE_OUTPUT_PER_1M`）。上游密钥仅供宿主机代理使用。

代理默认只读取仓库根目录的 `.env`。也可用 `EXPERIMENT_ENV_FILE` 或在 `check`、`serve` 前加 `--env-file <文件>` 指定其他文件。命令行选项优先，每次只读取一个文件。进程中已有的同名环境变量优先于文件中的值。

`check` 在本地检查上游密钥是否已配置并显示模型映射，不向上游发送请求。`serve` 使用单独设置的 `EXPERIMENT_API_KEY` 作为本地代理令牌，不能与上游密钥相同。`--log` 指定请求统计文件，`--max-requests` 可限制本次服务接收的请求总数。转发需使用当前环境的 HTTP(S) 代理时加 `--use-proxy`。

```bash
python -m scripts.reproduction.blackbox_api check
python -m scripts.reproduction.blackbox_api serve --port 18080 --log results/api_calls.jsonl
```

在运行实验的环境中设置以下变量。

| 变量 | 用途 |
| --- | --- |
| `EXPERIMENT_API_BASE_URL` | 宿主机默认地址为 `http://127.0.0.1:18080/v1`。容器能够访问宿主机代理时，可使用 `http://host.docker.internal:18080/v1`。 |
| `EXPERIMENT_API_KEY` | 填写与宿主机代理一致的本地令牌。 |
| `EXPERIMENT_MODEL` | 填写上游模型标识或代理中已配置的模型别名。 |

在启动 `run_agent` 的终端导出这三个变量。只有 Agent 复现配置了 `EXPERIMENT_API_BASE_URL` 时，脚本才会传入实验接口变量并开启沙箱网络访问。任务设计和独立评审不继承这些变量。需要从容器内访问宿主机代理时，启动 `serve` 需加 `--host 0.0.0.0`；在 Linux 原生 Docker Engine（含 WSL 内安装的 Docker）中运行容器还需传入 `--add-host=host.docker.internal:host-gateway`。

## 3. 生成任务并人工定稿

```bash
python -m scripts.reproduction.design_tasks "$papers"
# 审查并编辑每篇论文的 task.md 和 task_derive.md 后执行
python -m scripts.reproduction.design_tasks "$papers" --approve
```

生成阶段按[任务设计提示词](task_prompt.md)为每篇论文设计复现实验与评分规则，具体研究契约边界、封闭分档规则与文档结构参见[论文复现任务设计指南](../../.agents/skills/repro-task-tuning/SKILL.md)及[任务与评审模板](../../.agents/skills/repro-task-tuning/references/templates.md)。检查原文定位、允许材料、评估项与分值、公开判定标准、证据要求、通过阈值、核对清单和资源预算。已有的两份任务文件可直接审核后定稿。需要重新生成时，先将两份草稿移到其他目录保存。

`--approve` 记录人工确认，移除脚本添加的草稿标记，并把两份任务和原论文的 SHA-256 写入 `task_approval.json`。已有定稿文件改动后需重新评审并定稿。人工和 Agent 都使用同一版本，且执行期只读取 `task.md`，不读取 `task_derive.md`。

## 4. 批量执行 Agent 复现

```bash
python -m scripts.reproduction.run_agent "$papers" --timeout 5400
```

设计、复现和评审均支持 `--model`、`--effort`、`--timeout`（每篇秒数）、`--codex` 和 `--prompt`。模板可用 `${paper_title}`、`${paper_dir}`、`${task_path}`、`${derive_path}`、`${pdf_path}` 和 `${output_dir}`，字面量美元符号写成 `$$`。默认用 Codex 的 `workspace-write`，批处理期间不会交互申请提权。需要 Docker 时，先确认守护进程可用。脚本保留 `DOCKER_HOST`，在缺少默认系统套接字且未指定地址时会自动查找常见用户态 Docker 套接字。

每次调用有独立的 `runs/run-…/`，位于 `task_design/` 或 `reproduction_agent/` 下，包含实际提示词 `prompt.md`、CLI 事件 `trace.jsonl`、`stderr.log`、`run.json` 及本次工作目录 `work/`。CLI 退出或超时后，脚本替换已知的认证值、用户主目录和本次会话的目录前缀，再写入轨迹和错误日志。

每次调用使用独立的临时 `HOME`、`CODEX_HOME`、`TMPDIR` 和 XDG 目录，结束后清理。脚本关闭项目根目录向上查找和项目指令加载，不继承个人配置、规则、插件、hooks 或 MCP 服务。`work/` 中有一个空 `.env`，供依赖就近查找。若上级目录也有 `.env`，脚本会在无此类上级文件的临时目录中执行，结束后将工作副本移回运行目录。`workspace-write` 仍允许读取工作目录外的文件。若需严格阻止跨路线读取，分别在仅有共同材料的独立环境执行。

脚本默认跳过同一定稿版本下已有完整产物和轨迹的运行。若交付目录已有完整的代码、环境和原始结果，但没有可关联的脚本运行记录，脚本也会跳过并提示。只有部分产物时继续执行。需要重跑并保留旧交付时传 `--force`；需要重跑并将旧交付自动归档至 `reproduction_agent/archived/` 后替换为新产物时传 `--replace`。

首次产物齐备且交付目录没有现有产物时，脚本复制 `env/`、`src/`、`results/` 和 `trace.jsonl` 到 `reproduction_agent/`。已有交付时，新结果留在对应的 `runs/run-…/work/`。交付时从同一次正式运行取代码、环境、结果和轨迹。`runs/` 留作本地复核。共享前检查交付副本中的日志和轨迹，保留复核所需的操作记录，移除凭据和本机路径。

人工路线将代码、环境、原始结果和过程记录 `trace.md` 留在 `reproduction_human/`。两条路线均可在宿主机执行。用最终交付目录作构建上下文，例如 `docker build -f env/Dockerfile .`。可将复跑所需的共享小文件放入 `src/`，在 `env/README.md` 说明来源、复跑命令和实际验证情况。

## 5. 双路线独立会话统一评审

确认各路线交付目录中的产物和轨迹来自选定的正式运行。评审读取交付目录，不会自动选取 `runs/` 中的新尝试。两次评审使用相同的模型、推理强度、定稿任务和评分规则，各自启动独立会话。需要指定模型与推理强度时，给两条命令传入相同的 `--model` 和 `--effort`。

```bash
python -m scripts.reproduction.judge "$papers" --route agent
python -m scripts.reproduction.judge "$papers" --route human
```

评审工作目录包含定稿任务、设计依据、论文与共用材料。`submission/` 仅复制对应路线的环境、源码、结果和轨迹，排除已有的 `judge.md`。启动评审会话前，脚本默认先在宿主机对 `submission/` 副本实测 `docker build -f env/Dockerfile .`；若提交包含 `env/offline_check.sh`，还会在新建镜像中以 `--network none` 断网执行该脚本（优先使用镜像自身工作目录，缺失时将只读挂载的 `/submission` 复制至容器内临时可写目录执行），并将构建与重放结果分别写入 `host_checks/docker_build.{json,log}` 与 `host_checks/offline_check.{json,log}` 供评审核验（未提供 `env/offline_check.sh` 时记录 `not_provided`，由评审依据 `env/README.md` 中的可执行离线步骤实际核验；调试或无 Docker 环境可传 `--skip-docker-check`）。评审根据保存的证据与宿主机预检日志离线复算，不重新发起在线实验请求。

每次评审的运行记录保存在 `reproduction_<route>/judge_runs/run-…/`。若已有评审报告，脚本在本次运行目录保留 `previous_judge.md`，再将新报告写入 `reproduction_<route>/judge.md`。
