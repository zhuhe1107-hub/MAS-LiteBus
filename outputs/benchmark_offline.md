# MAS-LiteBus Benchmark — Offline (Deterministic Agents)

本报告仅包含**确定性模板 Agent** 在同进程下跑出的对比, 不含 LLM 调用. 适合在评审无网环境下复测, 数据完全可复现 (固定哈希 embedding + 模板逻辑). LLM 数据见 `benchmark_llm.md`, 跨进程 IPC 专项见 `benchmark_ipc.md`.

_(每模式重复运行 3 次; 计数类指标显示 mean ±样本标准差(n-1), 总耗时显示 mean ±95% 置信区间半宽 (t 分布))_

## 多模式对比

| 指标 | text (累积) | text_v2 (合理基线) | text + memory | protocol (no memory) | protocol (full) |
|---|---:|---:|---:|---:|---:|
| Agent 消息数 | 40 | 40 | 40 | 44 | 44 |
| 通信字符数 (text_chars 或 protocol_chars) | 53825 | 22849 | 26616 | 15380 | 17661 |
| 估算 token (chars / 1.8) | 29903 | 12694 | 14787 ± 91.2 | 8544 | 9812 |
| 非文本状态传递次数 | 0 | 0 | 0 | 40 | 40 |
| 状态字节数 (累计) | 0 | 0 | 0 | 25600 | 25600 |
| 总耗时 (秒) | 0.581766 ±0.039514 | 0.573492 ±0.038672 | 0.591523 ±0.073688 | 0.458832 ±0.027722 | 0.591441 ±0.112197 |
| 记忆检索次数 | 0 | 0 | 10 | 0 | 10 |
| 记忆命中率 | 0.0% | 0.0% | 90.0% | 0.0% | 90.0% |
| 本地语料检索次数 | 10 | 10 | 2 | 10 | 2 |
| 沙箱执行失败 (代码解析正常但运行期出错) | 0 | 0 | 0 | 0 | 0 |

## 相对基线的提升

> 符号规则: **正号 = 优于基线**, 负号 = 劣于基线. 例如 `耗时 +20%` = 比基线快 20%, `耗时 -40%` = 比基线慢 40%.

- **text (累积)** 相对 text_v2 (合理基线): token(估算) -135.6%, 通信字符 -135.6%, 耗时 -1.4%, 本地检索次数 +0.0%, 消息数 +0.0%, 命中率 +0.0%
- **text + memory** 相对 text_v2 (合理基线): token(估算) -16.5%, 通信字符 -16.5%, 耗时 -3.1%, 本地检索次数 +80.0%, 消息数 +0.0%, 命中率 +90.0%
- **protocol (no memory)** 相对 text_v2 (合理基线): token(估算) +32.7%, 通信字符 +32.7%, 耗时 +20.0%, 本地检索次数 +0.0%, 消息数 -10.0%, 命中率 +0.0%
- **protocol (full)** 相对 text_v2 (合理基线): token(估算) +22.7%, 通信字符 +22.7%, 耗时 -3.1%, 本地检索次数 +80.0%, 消息数 -10.0%, 命中率 +90.0%


## 记忆复用准确性 (vs gold prior task ids)

| 模式 | scored | P@k | R@k | F1@k | MRR |
|---|---:|---:|---:|---:|---:|
| text + memory | 8/8 | 100.0% | 100.0% | 100.0% | 1.0000 |
| protocol (full) | 8/8 | 100.0% | 100.0% | 100.0% | 1.0000 |

每个任务在 `tasks/continuous_tasks.json` 里都标注了 `gold_prior_task_ids` (理论上应该被复用的前序任务). 分数把 task_id 通过当前 run 的 task→memory 映射翻译为 gold memory_ids, 与系统实际 `memory_refs` 求交集计算 P/R. 冷启动任务(无 gold prior) 不计入分母. 评分在 **每任务 k = |gold_i| (R-precision / recall@R)** 下进行, 而非固定 k=3 — 否则 gold 集合大于检索预算的任务永远到不了 recall=1, gold 集合很小的任务永远到不了 precision=1, 头部数字就只反映数据集形状而非检索质量. **MRR 衡量 retrieve 列表第 1 名是不是 gold**, 1.0 意味着每次最相关的记忆都排在头部. (多次重复显示 mean ±std)


## 消融归因 (相对 text_v2 基线)

| 增量 | 字符 | token | 本地检索 | 记忆命中率 |
|---|---:|---:|---:|---:|
| +memory 单独贡献 (NL 不变) | -16.5% | -16.5% | +80.0% | 90.0% |
| +protocol 单独贡献 (memory 不变) | +32.7% | +32.7% | +0.0% | 0.0% |
| +protocol + memory 合计 | +22.7% | +22.7% | +80.0% | 90.0% |

两项单独收益叠加 +16.2% vs 合计 +22.7% — 合计高出叠加 +6.5%, 即合计大于纯线性叠加 (超可加): memory 命中后 retrieve 文本变短, 协议封装在更短的内容上进一步压缩, 两机制收益相互放大.


## 结论

- **通信效率**: 结构化协议把 Agent 间长上下文压缩为动作/参数/结果/能力/引用, 字符与 token 节省显著.
- **非文本状态传递**: 128 维签名 count-sketch 向量 (多哈希分桶 + 字符 trigram/CJK 二元组子词特征 + sublinear TF 加权) 经 `multiprocessing.shared_memory` 跨进程引用; socket 只承载短 shm_name, 检索 worker 通过 `attach()` 按名读出向量 (见 `shm_attach_count`), 不从原始 NL 文本重新编码.
- **共享记忆**: SQLite (WAL) 在 coordinator/retriever/summarizer 三个进程之间安全并发, 后续任务在标签和语义相似度上命中前序记忆.
- **真实 IPC 成本**: protocol_ipc 模式可被 `ps -ef | grep worker` 与 `ls /dev/shm` 直接观察, 不是同进程函数调用伪装的"协作".

本报告由 `scripts/run_benchmark.py --mode all --repeat N` 自动生成.
