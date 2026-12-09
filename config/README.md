# 本机配置

先将 `.env.example` 复制到 `.env`，填入自有 `DEEPSEEK_API_KEY` 与 `DASHSCOPE_API_KEY`。环境变量包含模型名称和供应商端点。启动脚本绑定本机回环，运行固定镜像。

## 首次启动与入库

在仓库根目录创建持久应用数据与 tokenizer 缓存目录。已有可用数据和缓存时，直接将它们的路径传给 `-AppData`、`-TiktokenCache`。缓存路径须位于当前项目目录内。

```powershell
New-Item -ItemType Directory -Force .\runtime\demo\app_data, .\runtime\demo\tiktoken_cache | Out-Null
$wenjuImage = 'ghcr.io/cinnamon/kotaemon@sha256:81de41b082007df14a788327cb0306f5f08f7ea4f1d8948d4083d7bbd66b6921'
$wenjuCache = (Resolve-Path '.\runtime\demo\tiktoken_cache').Path
docker run --rm --mount "type=bind,source=$wenjuCache,target=/tokenizer-cache" `
  -e TIKTOKEN_CACHE_DIR=/tokenizer-cache --entrypoint /app/.venv/bin/python $wenjuImage `
  -c "import tiktoken; print(tiktoken.get_encoding('cl100k_base').name)"
```

先按[首页](../README.md#本机启动)拉取固定镜像。预热命令在缓存为空时从 tokenizer 公共资源地址下载词表，无需模型密钥。看到 `cl100k_base` 后，用首页的启动命令挂载这两个目录。应用数据目录由应用写入本机数据库与索引。

在「文件 → 文档库 → 上传文件」选择 `corpus/httpx/docs/` 的 12 份 Markdown，点「上传并索引」，等待文件列表出现 12 份文档后再问答。入库会消耗 embedding 请求次数，首次入库请按自身额度用单独的启动会话，设置足够的 embedding 次数，再以新的会话做问答。真实验证使用已初始化的应用数据和缓存，首次跨机器入库与启动尚未完整复验。

## 启动参数

| 参数 | 行为 |
| --- | --- |
| `-SessionId` | 标识独立账本，重启同一会话会续用原账本 |
| `-BudgetCny` | 新会话需明确的估算预算，默认请求上限为 chat 4、embedding 6、rerank 6 |
| `-Limits` | 新会话可显式指定次数上限，例如入库会话使用 `-Limits 'embedding:20,chat:4,rerank:6'` |
| `-ProductUi 0` | 停用文据品牌、主题和帮助页 |
| `-ChineseUi 0` | 停用中文界面替换，回答语言按各自设置读取 |
| `-RetrievalTrace 0` | 停用新问答的检索过程采集 |

账本位于 `runtime/sessions/<SessionId>/budget_ledger.json`，供核对次数和费用估算。估算与实际账单可能不同。若服务自动生成标题、给出建议或调用 LLM 相关性评分，这些调用也计入额度。

`flowsettings.demo.py` 是固定版本 Kotaemon 配置的改编。主要配置包括 DeepSeek、DashScope、证据引用和默认中文回答。第三方来源与许可见 [声明](../THIRD_PARTY_NOTICES.md)。
