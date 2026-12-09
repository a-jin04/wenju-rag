# HTTPX 检索评测

冻结语料为 HTTPX 0.29.0 的 12 份 Markdown，见 [语料清单](../corpus/httpx/SOURCES.md)。`httpx_questions_v2.jsonl` 包含 20 道题、证据片段、dev/holdout 分组和相关改写分组。19 道有依据的题计入检索指标，资料外题单独观察。

- 三策略基线在固定镜像、同一套语料、相同问题和 top5 下对比，关闭重排。评分以规范化空白后的原文子串匹配为依据。
- 重排实验从同一批向量候选比较重排前后的 top5。按问答题计算证据命中、完整事实命中和首个证据的平均倒数排名。改写题沿原分组保留，结果属于当前小样本。
- `python scripts/recompute_metrics.py` 复算三策略文本匹配，并汇总重排逐题评分。两部分使用已经记录的数据，运行时无需模型调用。

`evidence_annotations_v2.md` 为证据标注，`evidence_check_v2.json` 为片段定位检查，`httpx_fact_groups_v1.json` 保留评分脚本使用的事实组定义。
