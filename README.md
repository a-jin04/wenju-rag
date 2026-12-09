# 文据 · 技术文档问答工作台

文据是面向开发者的技术文档智能问答与 RAG 检索分析工作台。选择文档即可用中文提问，点击回答中的引用回看原文。检索面板展示当前请求的候选片段、重排变化和最终返回结果，方便检查检索为什么保留或淘汰某一条证据。

![文据中文问答和原文引用](docs/images/chinese-qa.png)

图中是已完成的历史实测问答，在当前界面打开。引用对应 HTTPX 原文中关于建立连接和等待数据块的两处说明。

## 能力与架构

- **检索策略评测**：在冻结的 HTTPX 文档与题集上比较 `text`、`vector`、`hybrid`，提供逐题结果、原文证据标注和可离线复算的指标。
- **Qwen3-Rerank 适配**：接入 DashScope `qwen3-rerank`，保留候选片段标识和重排分数。用同一批向量候选对照重排前后的 top5，避免候选池变化干扰比较。
- **检索过程可视化**：在同一次请求内记录候选快照、排名变化和最终检索返回，展开条目可看片段 ID、分数和摘要。采集复用现有供应商调用；完整入模内容未采集，答案引用以回答中的标记为准。
- **中文产品化适配**：在 Kotaemon 与 Gradio 上增加「文据」界面、默认中文回答、中文帮助、原文引用入口与四列候选对照。向量检索使用 DashScope `text-embedding-v4`，回答使用 DeepSeek。
- **本机运行保护**：固定 Docker 镜像，绑定回环地址。启动入口需要显式指定会话与预算，账本记录模型请求和费用估算。

```mermaid
flowchart LR
    A["选定文档与问题"] --> B["Kotaemon 检索：text / vector / hybrid"]
    B --> C["可选 Qwen3 重排"]
    C --> D["最终片段与证据准备"]
    D --> E["DeepSeek 回答与引用"]
    B -. "候选快照" .-> F["本次检索过程"]
    C -. "排名与分数" .-> F
    D -. "最终返回标记" .-> F
```

![本次检索过程与候选排名](docs/images/retrieval-trace.png)

图中为另一次真实混合检索。全文与向量分支合计 50 个候选条目，涉及 25 个唯一片段。重排第 4 名与第 3 名是同一 `exceptions.md` 片段，问答检索阶段按 Chunk ID 保留首次出现，最终保留的是重排第 1、3、5、7、9 名。展开项的原始分数 `-1` 是全文分支的占位值，重排分数另列。本次中文正文只展开了连接超时的解释，读取超时的依据可在引用原文中查看。[查看中文帮助截图](docs/images/help.png)

## 实测结果

固定语料为 HTTPX 0.29.0 的 12 份官方文档，共 25 个片段。题集冻结 20 题，下表以其中 19 道可回答问题为分母。证据命中 @K 表示前 K 条中至少有一条包含任一人工标注的原文证据片段，复算按规范化空白后的子串匹配。MRR 取首次命中排名的倒数平均值，未命中按 0 计。这些指标衡量证据召回，答案事实覆盖另行观察。

| 实验 | 证据命中 @3 | 证据命中 @5 | MRR |
| --- | ---: | ---: | ---: |
| 全文检索 | 15/19 | 15/19 | 0.7281 |
| 向量检索 | 17/19 | 18/19 | 0.9053 |
| 混合检索 | 17/19 | 18/19 | 0.8439 |
| 同一批向量候选 + Qwen3 重排 | 19/19 | 19/19 | 1.0000 |

重排实验使用同一批最多 20 条向量候选，平均增加约 1.5 秒/题。候选规模接近这次语料的 25 个片段，结果限于该小样本。生成质量尚未进行整套评测。

在仓库根目录用 Python 离线复算，无需 Docker 或模型密钥：

```powershell
python scripts/recompute_metrics.py
```

三策略实验从保留的片段文本重新匹配证据。重排实验汇总已保存的逐题评分，完整的原始候选响应留在本地实验环境。

## 本机启动

验证环境为 Windows、PowerShell、Docker Desktop，使用以下固定镜像。首次使用需自行拉取镜像，启动脚本使用本机已存在的镜像。

```powershell
docker pull ghcr.io/cinnamon/kotaemon@sha256:81de41b082007df14a788327cb0306f5f08f7ea4f1d8948d4083d7bbd66b6921
Copy-Item .env.example .env
```

在 `.env` 填入自己的 DeepSeek 和 DashScope 密钥。首次启动前，按 [首次启动与入库](config/README.md#首次启动与入库) 创建应用数据目录并准备 tokenizer 缓存。然后指定两者的路径：

```powershell
.\scripts\start_ui.ps1 -SessionId wenju-demo -BudgetCny 0.20 -Port 7890 `
  -AppData (Resolve-Path '.\runtime\demo\app_data').Path `
  -TiktokenCache (Resolve-Path '.\runtime\demo\tiktoken_cache').Path
```

打开 `http://127.0.0.1:7890`。在聊天页选择「在所选文件中搜索」并选中文档。可在设置中切换向量检索、片段数 5、开启重排。首次体验可关闭思维导图和 LLM 相关性评分，然后提问「HTTPX 中 ConnectTimeout 和 ReadTimeout 有什么区别？」完成后运行 `.\scripts\stop_ui.ps1`，应用数据和账本会保留。

本项目已验证使用初始化数据的启动和问答。首次入库指引依据固定镜像和启动脚本整理，新机器从空目录到入库的完整流程尚未复验。[配置与开关](config/README.md) · [语料固定版本与来源](corpus/httpx/SOURCES.md)

## 开源来源与许可

底层 UI、索引与问答流程来自 Kotaemon 和 Gradio。此仓库提供文据的产品适配、运行补丁、评测脚本及材料。项目代码采用 [Apache-2.0](LICENSE)，HTTPX 语料及其引用保留 [BSD-3-Clause](corpus/httpx/LICENSE.md)。详情见 [第三方声明](THIRD_PARTY_NOTICES.md)。
