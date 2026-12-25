# 文据 · 技术文档问答与检索分析

文据面向开发者，提供从文档入库、检索与重排，到中文问答和原文引用的 RAG 工作流。选定文档后即可提问，点击回答中的引用查看原文，或展开「本次检索过程」检查候选如何变动、哪些片段最终被保留。

**实测结果**　每题固定 20 条向量候选，接入 Qwen3-Rerank 后，证据命中 @3 从 **17/19 提升到 19/19**，MRR 从 **0.9053 提升到 1.0000**。重排阶段平均额外耗时约 **1.5 秒/题**。

[检索过程](#检索过程) · [评测与实现细节](docs/technical-notes.md) · [本机启动](#本机启动)

> **[文据 Lite｜一次真实手册问答](wenju_lite/README.md#一次真实手册问答)**：用 nice!nano 键盘控制器的官方手册实测一次 DeepSeek Flash，答出要找的 `NICENANO` 盘和 `.uf2` 文件应放的位置，两处都能回到原文。公开代码可无 Key 复跑检索、引文核对和脚本测试，不包含这次真实调用入口。下方仍是原 Kotaemon 网页版及其检索指标。

> **[文据 Web｜Windows 开发预览](web-preview/README.md)**：在本机把 Word、文字版 PDF 和 Markdown 加入资料夹，查原文、看带出处的步骤卡，也可换版撤回和备份恢复。不需要模型密钥；与 Lite 并行。

![文据的中文回答及两处行内引用，右栏高亮 HTTPX 原文](docs/images/chinese-qa.png)

## 核心实现

- **检索评测**。冻结 HTTPX 语料、问题与原文证据，比较全文、向量、混合三种策略。提供逐题结果与离线评分脚本。
- **重排适配**。接入 DashScope Qwen3-Rerank，按接口返回的索引把分数映射回原片段。对照实验固定候选池，比较重排前后的前 5 条。
- **请求级检索可视化**。记录本次请求重排前的候选、重排分数和最终返回片段。展开条目可查看片段 ID、分数和摘要。采集复用已有调用。
- **工程化交付**。提供默认中文回答、原文引用和中文帮助。启动入口固定镜像、绑定本机回环，并按会话记录模型请求次数与费用估算。

## 技术架构

~~~mermaid
flowchart TB
    subgraph Index["文档入库"]
        direction LR
        A["上传文档"] --> B["解析与分块"]
        B --> L["LanceDB 文档与全文索引"]
        B --> IE["片段 Embedding"] --> C["Chroma 向量索引"]
    end
    subgraph Query["在线问答"]
        direction LR
        D["问题与文档范围"] --> E["按检索策略分流"]
        E --> X["全文召回"] --> P["候选汇集"]
        E --> QE["查询 Embedding"] --> V["向量召回"] --> P
        P --> F["可选 Qwen3-Rerank"] --> G["最终片段与证据准备"]
        G --> H["DeepSeek 中文回答与原文引用"]
    end
    L --> X
    C --> V
    L -. "回读片段" .-> V
    P -.-> T["本次检索过程"]
    F -.-> T
    G -. "最终检索返回" .-> T
~~~

片段和查询向量均由 text-embedding-v4 生成。全文检索只走全文分支，向量检索走查询 Embedding 与向量分支，混合检索汇集两路结果。查看 [重排适配器](src/rerankers/dashscope_rerank.py) 或 [检索过程实现](src/retrieval_trace/runtime_trace.py)。

## 检索过程

![真实混合检索中的候选排名、片段详情和最终保留状态](docs/images/retrieval-trace.png)

图中一次混合检索汇集了 50 条候选记录，涉及 25 个唯一片段，最终返回 5 条。排名与保留状态的差异可结合 [去重与样例说明](docs/technical-notes.md#从检索结果读到答案依据) 查看。

## 检索效果

固定样本为 HTTPX 0.29.0 的 12 份文档、25 个片段。20 道题中，19 道可回答题纳入指标。证据命中 @K 表示前 K 条至少包含一处标注证据。这组数据衡量证据检索表现，生成质量未做系统评测。

| 策略 | 证据命中 @3 | 证据命中 @5 | MRR |
| --- | ---: | ---: | ---: |
| 全文检索 | 15/19 | 15/19 | 0.7281 |
| 向量检索 | 17/19 | 18/19 | 0.9053 |
| 混合检索 | 17/19 | 18/19 | 0.8439 |
| 同批向量候选 + Qwen3-Rerank | **19/19** | **19/19** | **1.0000** |

样本中，英文语料上的中文跨语言题暴露了全文词法匹配的局限，证据命中 @3 为 7/10，向量检索为 9/10。混合检索也出现过结果挤占。默认超时题的向量首条命中了证据，但混合结果的前 5 条被全文候选占满，导致该题未命中。

重排对照中每题实测均为 20 条向量候选，已接近语料总量。约 1.5 秒来自额外重排阶段的单独计时，端到端延迟差未测。结果限于该样本。可运行 `python scripts/recompute_metrics.py` 离线复算基线，并汇总已保存的重排逐题评分。[评分口径与样例说明](docs/technical-notes.md)

## 本机启动

在 Windows 上准备 Docker Desktop、PowerShell 及自己的 DeepSeek 和 DashScope 密钥。拉取固定镜像，复制配置模板，并将密钥填入 `.env`。

~~~powershell
docker pull ghcr.io/cinnamon/kotaemon@sha256:81de41b082007df14a788327cb0306f5f08f7ea4f1d8948d4083d7bbd66b6921
Copy-Item .env.example .env
~~~

按 [首次启动与入库](config/README.md#首次启动与入库) 准备数据目录与 tokenizer 缓存，再启动：

~~~powershell
.\scripts\start_ui.ps1 -SessionId wenju-demo -BudgetCny 0.20 -Port 7890 `
  -AppData (Resolve-Path '.\runtime\demo\app_data').Path `
  -TiktokenCache (Resolve-Path '.\runtime\demo\tiktoken_cache').Path
~~~

打开 [本机文据](http://127.0.0.1:7890)，选取文档后提问。结束时运行 `.\scripts\stop_ui.ps1`。已验证使用初始化数据的启动与问答，新机器从空目录入库的完整流程尚未复验。

## 开源来源与许可

底层界面和问答流程基于 Kotaemon 与 Gradio。本仓库提供文据产品适配、重排与观测补丁、运行保护和评测材料。项目代码采用 [Apache-2.0](LICENSE)，HTTPX 语料保留 [BSD-3-Clause](corpus/httpx/LICENSE.md)。[第三方声明](THIRD_PARTY_NOTICES.md)
