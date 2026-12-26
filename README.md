# 文据：从文档里找回原文

文档多了，不用在几份 Word、PDF 里来回翻。把文件加进文据，在本机提问，点开结果就能回到原来的页码、段落或行号。找步骤时，文据会列出有出处的步骤，不把没找到的内容补写成答案。

**推荐使用：[文据工作台（Windows）](web-preview/README.md)**  
[下载 Windows ZIP](https://github.com/a-jin04/wenju-rag/raw/refs/heads/main/web-preview/downloads/wenju-r25-win.zip) · [下载包 SHA-256](web-preview/downloads/SHA256SUMS.txt)

## 一分钟了解怎么用

1. 加入一份 Word、文字版 PDF 或 Markdown，选它做本次搜索。
2. 试问「ZX-640 的琥珀色灯在闪代表什么？」。[合成英文手册](web-preview/examples/r26-synthetic-indicators.md)的原文在第 5 行。型号改成 ZX-641，应回到另一条原文。
3. 点结果查看出处。查原文不需要密钥；可选模型问答须另行启用，预览本次发送的片段后才能确认。

真实网页验收用了合成资料；首次解压和启动修复在已有依赖的 Windows 上做了离线干跑。没有宣称全新 Windows、扫描件 OCR 或所有文档的准确率。新版使用独立书架，Kotaemon / Lite 资料不会自动迁移。[启动、验证与回退说明](web-preview/README.md)。

## 历史版本与检索实验

首次使用直接选上面的工作台。下面保留旧实现、资料和实验，用于回顾、复现，或继续访问原有资料：

- [旧 Kotaemon 网页版和完整技术演示](https://github.com/a-jin04/wenju-rag/blob/4e71dd0b225501348f2f253388e53b93edcfba17/README.md) · [检索与重排记录](docs/technical-notes.md)。原 HTTPX 固定样本中，重排把证据命中 @3 从 17/19 提升到 19/19；这不是新版答案准确率。
- [文据 Lite（历史版）](wenju_lite/README.md) · [原 Web 开发预览（历史快照）](https://github.com/a-jin04/wenju-rag/blob/4e71dd0b225501348f2f253388e53b93edcfba17/web-preview/README.md)。

[Apache-2.0](LICENSE) · [第三方声明](THIRD_PARTY_NOTICES.md)
