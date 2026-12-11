# 文据 · 技术文档问答与检索分析

文据面向开发者，提供从文档入库、检索与重排，到中文问答和原文引用的 RAG 工作流。选定文档后即可提问，点击回答中的引用查看原文，或展开「本次检索过程」检查候选如何变动、哪些片段最终被保留。

**实测结果**　同一批向量候选接入 Qwen3-Rerank 后，证据命中 @5 从 **18/19 提升到 19/19**，MRR 从 **0.9053 提升到 1.0000**。重排阶段平均约 **1.5 秒/题**。

[检索排名截图](docs/images/retrieval-trace.png) · [评测与实现细节](docs/technical-notes.md) · [本机启动](#本机启动)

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
        A["上传文档"] --> B["解析与分块"] --> C["全文索引与向量索引"]
    end
    subgraph Query["在线问答"]
        direction LR
        D["问题与文档范围"] --> E["全文 / 向量 / 混合检索"]
        E --> F["可选 Qwen3-Rerank"] --> G["最终片段与证据准备"]
        G --> H["DeepSeek 中文回答与原文引用"]
    end
    C --> E
    E -.-> T["本次检索过程"]
    F -.-> T
    G -. "最终检索返回" .-> T
~~~

文档和全文检索使用 LanceDB，向量索引使用 Chroma，向量由 text-embedding-v4 生成。查看 [重排适配器](src/rerankers/dashscope_rerank.py) 或 [检索过程实现](src/retrieval_trace/runtime_trace.py)。

## 检索效果

固定样本为 HTTPX 0.29.0 的 12 份文档、25 个片段。20 道题中，19 道可回答题纳入指标。证据命中 @K 表示前 K 条至少包含一处标注证据。这组数据衡量证据检索表现，生成质量未做系统评测。

| 策略 | 证据命中 @3 | 证据命中 @5 | MRR |
| --- | ---: | ---: | ---: |
| 全文检索 | 15/19 | 15/19 | 0.7281 |
| 向量检索 | 17/19 | 18/19 | 0.9053 |
| 混合检索 | 17/19 | 18/19 | 0.8439 |
| 同批向量候选 + Qwen3-Rerank | **19/19** | **19/19** | **1.0000** |

重排使用同一批 20 条向量候选，已接近语料总量。结果限于该样本。可运行 `python scripts/recompute_metrics.py` 离线复算基线，并汇总已保存的重排逐题评分。[评分口径与样例说明](docs/technical-notes.md)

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
