# HTTPX 官方文档语料清单

- 来源仓库：https://github.com/encode/httpx
- 版本：release 0.29.0（2026-11-26 发布）
- 固定提交：`c894c553dbbc6ecc25843d9ea8159a1e826f01d3`
- 抓取时间：2026-12-07 08:49 +08:00
- 许可：BSD-3-Clause，原文见 [LICENSE.md](LICENSE.md)
- 抓取方式：GitHub Contents API 按固定提交读取 Markdown 原文；本机直连 `raw.githubusercontent.com` 失败，未下载整套仓库，未下载图片和外链页面。
- 机器清单与逐文件 SHA256：[fetch-manifest.json](fetch-manifest.json)

## 覆盖范围

| 文件 | 主要章节 | 对应主题 |
| --- | --- | --- |
| `docs/quickstart.md` | Response Content / JSON / Headers / Streaming / Timeouts / Exceptions | 基础请求、响应、流式、默认超时、异常入口 |
| `docs/clients.md` | Why use a Client / Usage / Sharing configuration / Merging | 同步 Client、配置复用、连接复用动机 |
| `docs/timeouts.md` | Setting and disabling / Fine tuning | connect/read/write/pool 四类超时及 PoolTimeout |
| `docs/resource-limits.md` | 全文 | `httpx.Limits` 三个默认值 |
| `docs/transports.md` | HTTP Transport / Mock / Mounts | 传输层、连接重试、自定义/挂载传输 |
| `docs/proxies.md` | HTTP Proxies / FORWARD vs TUNNEL / SOCKS | 代理配置、HTTPS 代理常见误区 |
| `docs/ssl.md` | Enabling and disabling verification / Configuring client instances | 证书校验、certifi、SSLContext、客户端证书 |
| `docs/exceptions.md` | The exception hierarchy | 异常继承树 |
| `docs/environment_variables.md` | Proxies / SSL_CERT_FILE / SSL_CERT_DIR | 环境变量与 `trust_env` |
| `docs/logging.md` | 全文 | `httpx` / `httpcore` 日志 |
| `docs/async.md` | Making Async requests / API Differences | AsyncClient、异步流式、asyncio/trio/anyio |
| `docs/troubleshooting.md` | Proxies | 代理握手超时、HTTPS 代理报错 |

## 未纳入本轮语料

- `docs/http2.md`、`docs/advanced/authentication.md`、`docs/advanced/event-hooks.md`、`docs/advanced/extensions.md`、`docs/advanced/text-encodings.md`、`docs/api.md` 等。
- 这些页面在固定提交中存在，但本轮语料按 10—12 个章节控制。`http2.md` 与 `authentication.md` 被有意排除，用于问题集中的资料外对照题。
- 图片、代码高亮样式、站点导航未保存；Markdown 中的相对链接保留原样，离线时不保证可点。

## 版本与许可说明

文档内容随上游版本变化。本目录保存的是 0.29.0 固定提交的快照，不自动跟随上游。再分发时保留 [LICENSE.md](LICENSE.md) 中的版权与许可声明；本项目仅将文档用于本地检索评测，不修改原文。
