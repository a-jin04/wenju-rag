# 文据 Web · Windows 开发预览

把本机的 Word、文字版 PDF、Markdown 加到资料夹，用日常问法找回原文。结果会标出文件名和真实页码、正文段落或行号。选择一份手册及一个小节后，文据能把顺序明确的操作列成步骤卡，每一步都能点回原文；找不到或顺序不清时，不拼出一套步骤。

这个目录与[文据 Lite](../README.md)并行，不会替换 Lite。Web 版包含多份资料搜索、换版与最近一次撤回、备份及恢复；不调用模型，不做扫描件 OCR。

## 第一次准备

用 **Windows x64、CPython 3.11**，在一个新的预览目录打开 PowerShell。精确验收环境是下方列明的 3.11.1；较新的 3.11 可先按这套步骤检查，但尚未实测，不必为了预览降级日常 Python。

**1. 创建只属于此目录的 Python 环境。** 之前建过环境时，用新的解压目录，不要覆盖原环境：

```powershell
if (Test-Path .\.venv) { throw '已有 .venv，请改用新的预览目录。' }
py -3.11 -I -B -c "import struct, sys; print(sys.version.split()[0], struct.calcsize('P') * 8)"
if ($LASTEXITCODE -ne 0) { throw '请先准备 Windows x64 的 CPython 3.11。' }
# 确认上一行输出 3.11.x 64。
py -3.11 -I -B -m venv .venv
if ($LASTEXITCODE -ne 0) { throw '创建独立环境失败。' }
$Python = '.\.venv\Scripts\python.exe'
```

**2. 从官方 PyPI 取锁定的 wheel。** 发布前核对了 53 个 UI wheel 和 1 个 PDF wheel 的官方文件名、平台和 SHA-256，源码不内附依赖。只有准备依赖时需要联网，不涉及你的文档。若下载与使用不在同一台机器，也可把已校验的两个 wheel 目录带到本机。校验不匹配或缺包就停，不要删掉哈希或随意换版本。

```powershell
$oldPipConfig = $env:PIP_CONFIG_FILE
$env:PIP_CONFIG_FILE = 'NUL'
$download = @('--isolated', '--disable-pip-version-check', 'download',
              '--index-url', 'https://pypi.org/simple', '--only-binary=:all:',
              '--no-deps', '--no-cache-dir', '--require-hashes')
try {
    & $Python -I -B -m pip @download --dest .\.wheelhouse\ui -r .\requirements-ui.sha256.txt
    if ($LASTEXITCODE -ne 0) { throw 'UI 依赖下载或校验失败。' }
    & $Python -I -B -m pip @download --dest .\.wheelhouse\pdf -r .\requirements-pdf.lock
    if ($LASTEXITCODE -ne 0) { throw 'PDF 依赖下载或校验失败。' }
} finally {
    $env:PIP_CONFIG_FILE = $oldPipConfig
}
```

**3. 断网也可以完成安装和自检。** 安装器再次检查锁定文件，只用选中的本地 wheel，UI 包放在 `.venv`，PDF 包放在 `_deps/pdf`。在同一个 PowerShell 接着运行：

```powershell
& $Python -I -B -X utf8 .\install_offline.py ui .\.wheelhouse\ui
if ($LASTEXITCODE -ne 0) { throw 'UI 依赖离线安装失败。' }
& $Python -I -B -X utf8 .\install_offline.py pdf .\.wheelhouse\pdf
if ($LASTEXITCODE -ne 0) { throw 'PDF 依赖离线安装失败。' }
& $Python -I -B -X utf8 .\install_offline.py check
if ($LASTEXITCODE -ne 0) { throw '依赖自检失败。' }
& $Python -I -B -X utf8 .\verify_installed.py
if ($LASTEXITCODE -ne 0) { throw '合成样例自检失败。' }
```

复现实验环境时，原步骤是在已有的 **CPython 3.11.1 x64** 上用 `py -3.11 -I -B -m venv --without-pip .venv`，再以那个目录的 Python 执行 `-I -B -X utf8 .\install_offline.py bootstrap`，用 Python 自带的 **pip 22.3.1 / setuptools 65.5.0** 建立空环境，随后离线安装相同的 53 个 UI wheel 及 pypdf 7.4.2。只有这个精确环境适用 `install_offline.py provenance` 的固定版本检查。无需在其他环境运行 `bootstrap` 或 `provenance`。

## 启动、试用和退出

1. 双击 **启动文据.cmd**，或在此目录的 PowerShell 运行 `.\启动文据.cmd`。它只监听 `127.0.0.1`，不公开共享、不启用 Gradio 遥测、不自动打开浏览器。把终端显示的本机地址打开。
2. 先用 [examples](examples/) 的自制样例。加入 PDF 后问「待机时无响应」，点击结果可看到原文在**第 3 页**。第 2 页没有可提取文字，会明确提示未索引。加入 Markdown 步骤样例，选中这份手册，问「测试页怎么打」，选小节后可逐步打开原文。
3. 结束时双击 **退出文据.cmd**。它只核对并停止本次由启动器记录的本机服务。资料夹保留在本地，再次启动可继续使用。

未配置时用 **7864**。如果 Windows 保留了 7864，或已有程序监听，文据会停止并提示，不会自动换端口或关闭别的进程。在本目录新建 `localhost-port.txt`，只写一个明确选定的端口数字（1024–65535），保存后重启。**17864 是此次实测用的端口，不是新默认，也不保证在你的电脑上空闲。** 无论选哪个端口，都只绑定 `127.0.0.1`。

默认资料写在此目录的 `runs/my-workbench`。更换或移除当前资料只改变程序保存的快照和索引，不改原文件。备份**含原文**，只在本机保管；恢复写入新的空资料夹，不覆盖也不会自动切换当前资料夹。分享这个预览时，只分享发布包，不转发自己的 `runs/`、备份、临时文件或环境目录。

## 验收范围

- **已验：** 在现有 Windows 的新建、不继承全局包的 CPython 3.11.1 环境，从锁定 wheel 离线安装。Word、文字 PDF、Markdown 三种合成资料通过无监听的实际 SQLite 检索自检。
- **已验：** 在同一台 Windows 用真实、独立 Edge 验了两条主流程：上传合成 Word/PDF、检索并点击原文与步骤出处；换版、撤回、备份、恢复到新资料夹、重启复用和退出。网页请求都在本机；这不是对 Edge 自身后台网络的系统级隔离承诺。
- **未验：** 全新 Windows、较新的 Python 3.11 补丁版、其他系统或你的真实资料。没有扫描件 OCR，没有生成式问答；没有文字、检索没命中或步骤不完整，并不表示资料里一定没有答案。

`SHA256SUMS.txt` 列出本预览内容的字节校验值，不包含它自身。
