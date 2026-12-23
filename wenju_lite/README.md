# 文据 Lite｜本地命令行预览

把一份本机 Markdown 导入独立资料库，在命令行检索，或用可复跑的脚本替身查看回答和引文。
这是独立于 Kotaemon 的 **Windows / Python 3.10+ 标准库预览**，不是旧版网页的新版本。
不需要网络、Key、安装依赖或启动服务。不配置替身时，只准备检索材料，不生成答案。

## 三步试用

从本目录打开 PowerShell。第一次选择一个尚不存在的库目录。

    $lib = Join-Path (Get-Location).Path 'brooklamp-demo-library'
    python -I -B -S -X utf8 .\wenju_preview.py import-file --file .\examples\brooklamp-s1.md --library $lib
    python -I -B -S -X utf8 .\wenju_preview.py ask --library $lib --offline-fixture .\examples\brooklamp-demo.json --query 'How long do I hold the blue button to pair the Brooklamp S1 dial?' --format text
    (Get-Content -Encoding UTF8 -LiteralPath (Join-Path $lib 'source\document.md'))[13]

回答标为「无 Key 脚本替身」，示例应显示 **4 秒**，并定位到 brooklamp-s1.md 第 14 行。
命令返回的是原文件名；实际核对的是独立资料库中的冻结副本。改变原 Markdown 不会悄悄改库，
同内容可重复导入，新内容用新库。

缺据和失败也可直接复跑：

    python -I -B -S -X utf8 .\wenju_preview.py ask --library $lib --offline-fixture .\examples\brooklamp-demo.json --query 'Can the Brooklamp S1 dial pair with two lamps at the same time?' --format text
    python -I -B -S -X utf8 .\wenju_preview.py ask --library $lib --offline-fixture .\examples\brooklamp-demo.json --query 'How do I check the Brooklamp S1 battery level?' --format text

第一个是**有召回后的脚本缺据回件**（insufficient_evidence，退出 0）；第二个是**模拟超时**
（execution_failed，退出 2），不算拒答。实际无召回另记 no_retrieved_evidence，不能证明资料没有答案。
也可用一条命令，在另一个新目录进行独立进程验收并生成 JSON 回执：

    python -I -B -S -X utf8 .\check_preview.py --run-dir .\brooklamp-acceptance

## 换自己的资料

导入固定磁盘上的一份 UTF-8 Markdown（至多 1 MB），然后以 ask 和自己的问题使用同一个库。
省略 --offline-fixture 只做本机检索与材料准备。自带脚本绑定示例源字节和三个指定问题，
不会套用到其他资料或任意问题。索引是 SQLite 字面 BM25，英文例子可复现；中英跨语检索可能漏召回。

引用要来自同轮实际提供的片段，并读回冻结 Markdown 核验文件、行列和逐字原文。
定位通过不等于结论正确或完整。本预览不验证真实模型、网页、旧库迁移、PDF/OCR、向量或重排。
旧版网页和它的检索指标不是本命令行预览的能力；此前基于独立 HTTPX 链路的单次真实回答也不是本例的实测。

许可：Brooklamp 示例是为本预览新写的虚构说明书和脚本，不含外部手册。单独分发时随附仓库 LICENSE
和 HTTPX 引用的 BSD-3-Clause 版权声明（仓库原件在 corpus/httpx/LICENSE.md），详见 NOTICE.md。
