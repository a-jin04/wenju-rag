# 文据 Lite｜本地命令行预览

把一份本机 Markdown 导入独立资料库，用命令行检索并核对原文。这里是 Windows / Python 3.10+
标准库预览，不替换原 Kotaemon 网页版。

## 一次真实手册问答

在同一命令行入口的本机实验接入中，用 nice!nano 键盘控制器的官方手册向 DeepSeek Flash 问了一次。
**下面是实际模型回件，不是脚本输出；公开代码不包含该次调用入口，不能在此仓库复跑真实生成。**

**问题：** After I enter the nice!nano bootloader, which USB drive should I look for, and where do I copy the .uf2 firmware file?

**模型回答原句：**

1. Look for a USB storage device named "NICENANO". [官方手册第 46 行](https://github.com/Nice-Keyboards/nice-keyboards-docs/blob/d7a84362d1e1cbcd3f93a1250807f35068ac4d44/docs/nice%21nano/getting_started.md?plain=1#L46)
2. Copy the .uf2 firmware file to that storage device. [官方手册第 48 行](https://github.com/Nice-Keyboards/nice-keyboards-docs/blob/d7a84362d1e1cbcd3f93a1250807f35068ac4d44/docs/nice%21nano/getting_started.md?plain=1#L48)

两处引文在同一次运行中逐字核回原文，人工复核了本题两个结论。仅验证一题，没有实际刷机，不代表整体准确率。

资料：Nice Keyboards《Getting Started》[固定版原文](https://github.com/Nice-Keyboards/nice-keyboards-docs/blob/d7a84362d1e1cbcd3f93a1250807f35068ac4d44/docs/nice%21nano/getting_started.md)，Copyright (c) 2020 Nick Winans，[MIT 许可](https://github.com/Nice-Keyboards/nice-keyboards-docs/blob/d7a84362d1e1cbcd3f93a1250807f35068ac4d44/LICENSE)。本仓库只链接该手册，不分发它的正文。

## 无 Key 离线复跑

下方使用自制的 Brooklamp S1 样例，与上面的真实手册是两份不同的资料。

从本目录打开 PowerShell。第一次选择一个尚不存在的库目录。

    $lib = Join-Path (Get-Location).Path 'brooklamp-demo-library'
    python -I -B -S -X utf8 .\wenju_preview.py import-file --file .\examples\brooklamp-s1.md --library $lib
    python -I -B -S -X utf8 .\local_manual.py excerpts --library $lib --query 'How long should I hold the blue button, and what does the lamp do to confirm the dial has paired?' --format text
    (Get-Content -Encoding UTF8 -LiteralPath (Join-Path $lib 'source\document.md'))[13,14]

以上命令离线导入、检索并读回原文，不生成回答。改变原 Markdown 不会悄悄改库，同内容可重复导入，
新内容用新库。

### 脚本回归

下面用明确标注的「无 Key 脚本替身」验证引文和状态，不是复跑上面的真实问答：

    python -I -B -S -X utf8 .\wenju_preview.py ask --library $lib --offline-fixture .\examples\brooklamp-demo.json --query 'How long do I hold the blue button to pair the Brooklamp S1 dial?' --format text

这道脚本题应显示 **4 秒** 并定位到 brooklamp-s1.md 第 14 行。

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
定位通过不等于结论正确或完整。公开预览不包含模型调用、网页、旧库迁移、PDF/OCR、向量或重排。
原 Kotaemon 网页和它的检索指标不是本命令行预览的能力。

许可：Brooklamp 示例是为本预览新写的虚构说明书和脚本，不含外部手册。单独分发时随附仓库 LICENSE
和 HTTPX 引用的 BSD-3-Clause 版权声明（仓库原件在 corpus/httpx/LICENSE.md），详见 NOTICE.md。
