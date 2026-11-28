# 用例复杂度度量（Test Manager）

控制面在 `/api/v1/catalog` 中为每个用例附带 `complexity`：

```json
{
  "level": "高",
  "score": 62.7,
  "dimensions": {"instruction": 8.1, "input": 9.6, "interaction": 14, "domain": 17, "output": 14}
}
```

前端用例列表用徽标显示 `低 / 中 / 高 / 超高`，悬停可看到总分与各维度分值。
度量完全由数据集统计得出，可复现、可重算：

```bash
make catalog          # 等价于 python3 tools/build_catalog.py
python3 tools/build_catalog.py --check   # 校验目录是否过期
```

默认数据源为 `AGENT_TEST_ROOT=/root/agent_test` 下的
`prdbench/PRDBench` 与 `claw-eval`。

## 分档

评分范围 0–100，四档共用同一阈值：

| 档位 | 分数区间 | 含义 |
| --- | --- | --- |
| 低 | 0–29 | 单文件、单轮、浅层输入输出，主要考察检索/整理 |
| 中 | 30–49 | 多文件或需要多步工具调用，有明确交付物 |
| 高 | 50–69 | 多模态输入、交互式 CLI、较长规格或多重校验 |
| 超高 | 70–100 | 大体量规格/数据、视频编辑或网页生成、验证面很宽 |

## Coding（PRDBench，50 条）

| 维度 | 上限 | 依据 |
| --- | --- | --- |
| requirement | 25 | `src/PRD.md` 字符数（15k 封顶 20 分）+ Markdown 章节数（20 章封顶 5 分） |
| verification | 25 | `evaluation/detailed_test_plan.json` 的指标数（40 条封顶） |
| interaction | 20 | `shell_interaction`×1.0 + `file_comparison`×0.8 + `unit_test`×0.35，按指标总数归一 |
| data | 15 | `aux_data.json` 依赖文件数（4 个封顶 10 分）+ 依赖体积（50 MB 封顶 5 分） |
| output | 15 | 文件比对指标数（8 条封顶 10 分）+ `evaluation/expected_*` 产物数（10 个封顶 5 分） |

分布（2026-11-28 快照）：低 2、中 25、高 19、超高 4。

- 最高：47 Library Management System（74.7）、25 Markov Chains（72.2）、
  43 Distributed File System（71.9）、49 MQTT IoT（71.4）
- 最低：18 Matrix Decomposition（24.8）、11 Local Data Platform（29.8）
- 典型：1 Restaurant Supply Chain（40.7，中，20 条评测指标、以交互式 CLI 为主）

## Claw（Claw-Eval，300 条）

| 维度 | 上限 | 依据 |
| --- | --- | --- |
| instruction | 20 | prompt 字符数（1500 字封顶） |
| input | 25 | 附件模态基线（视频 20 / 音频 17 / 图片 14 / 文档 12 / 代码或数据 6）+ 数量与体积加成 |
| interaction | 20 | multi_turn 固定 18；网页生成/视频编辑/工具型工作流 10–14；简单整理 4 |
| domain | 20 | 类别基础难度（视频 OCR/编辑/文档抽取 1.0，视频问答 0.8，工作流 0.6，邮件整理 0.3）×20 |
| output | 15 | 交付物复杂度（网页/视频产物 14，文档抽取 10，问答 6，整理 4） |

分布（2026-11-28 快照）：

| 档位 | 用例数 | 低 | 中 | 高 | 超高 |
| --- | ---: | ---: | ---: | ---: | ---: |
| general | 161 | 30 | 119 | 12 | 0 |
| multi_turn | 38 | 0 | 38 | 0 | 0 |
| multimodal | 101 | 0 | 0 | 89 | 12 |
| 合计 | 300 | 30 | 157 | 101 | 12 |

- 最高：M098 video craft webpage（77.0）、M093 movie concat subtitle（74.5）、
  M088 movie clip extraction（74.0）
- 最低：T009 contact lookup（21.0）、T001 email triage（21.2）、
  T005 email reply draft（21.2）
- multi_turn 全部落在中档：prompt 短且无附件，但多轮交互固定给 18 分；
  若后续数据集中能看到真实轮次，可把 `interaction` 改成按轮数计分。

## 注意事项

- 这是启发式度量，不是人工难度标注；它衡量的是“完成该任务所需的规格理解、
  输入模态、交互步数与验证面”，不代表模型实际失败率。
- coding 的复杂度读取评测资产；`debug/eval` 阶段复用同一份评分。
- claw 的附件体积取 `claw-eval/<task_id>/fixtures/**` 的实际大小。未解压
  `fixtures.tar.gz` 时，部分任务的体积会低估（数量与模态仍计入）。
- 目录文件由脚本整体重写；手工修改 `prdbench_catalog.json` 会被下一次
  `make catalog` 覆盖。新增字段请改 `tools/build_catalog.py`。
