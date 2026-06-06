# MAS-LiteBus Benchmark — LLM (Ollama llama3:8b)

本报告所有模式都接入 **Ollama llama3:8b**, token 计数为 Ollama `/api/chat` 报回的真实 BPE 数 (`prompt_eval_count` / `eval_count`), 不是 chars/1.8 估算. **不包含 `protocol_ipc` 模式** — IPC worker 子进程暂未集成 LLM 后端 (httpx client 在 fork 后状态冲突), 因此把它放在 `benchmark_ipc.md` 里跟模板 protocol 对比, 避免不公平 latency 比较.

**关于 `llm_parse_failures`**: 该指标统计的是开源小模型 (llama3:8b Q4_0) 偶尔不严格遵守 「只输出 JSON」指令的次数, 例如包了一层 markdown 代码块或前面加了一句解释. 系统在 `mas_litebus/agents/*.py` 的每个 Agent 入口都用 try/except 兜底, **解析失败时自动降级到确定性模板逻辑**, 任务不会丢失, 流水线不会中断 (这一行为也包含在单元测试套件中). 所以 parse_failure 反映的是「LLM 输出格式稳定性」, 而不是「系统失败率」. 实测把失败率压到 0 需要换更大模型 (Qwen2.5-32B / Llama3.3-70B) 或专门的 fine-tune; 我们试过 Ollama 的 `format=json` 强约束模式, 在 llama3:8b 上单次延迟从 3s 涨到 13s 但失败率没显著下降, 因此最终选择: 保留强格式提示 + 容错 JSON 抽取 + 失败自动回退到模板, 不开 `format=json`.

## 多模式对比

| 指标 | text (累积) | text_v2 (合理基线) | text + memory | protocol (no memory) | protocol (full) |
|---|---:|---:|---:|---:|---:|
| Agent 消息数 | 40 | 40 | 40 | 44 | 44 |
| 通信字符数 (text_chars 或 protocol_chars) | 45077 | 23198 | 25117 | 15145 | 17358 |
| 估算 token (chars / 1.8) | 25043 | 12888 | 13954 | 8414 | 9643 |
| 非文本状态传递次数 | 0 | 0 | 0 | 40 | 40 |
| 状态字节数 (累计) | 0 | 0 | 0 | 25600 | 25600 |
| 总耗时 (秒) | 132.847080 | 107.852100 | 107.066413 | 70.078503 | 56.522703 |
| 记忆检索次数 | 0 | 0 | 10 | 0 | 10 |
| 记忆命中率 | 0.0% | 0.0% | 80.0% | 0.0% | 80.0% |
| 本地语料检索次数 | 10 | 10 | 3 | 10 | 3 |
| **--- LLM 真实 token (Ollama 报回) ---** | — | — | — | — | — |
| LLM 调用次数 | 40 | 40 | 32 | 40 | 33 |
| LLM prompt tokens (真 BPE) | 17767 | 16329 | 20348 | 10148 | 8620 |
| LLM completion tokens | 5622 | 5947 | 5607 | 3949 | 3137 |
| LLM 总 token | 23389 | 22276 | 25955 | 14097 | 11757 |
| LLM 平均单次延迟 (ms) | 3303.9 | 2677.7 | 3320.8 | 1735.5 | 1686.6 |
| LLM 解析失败 (JSON 格式不规范, 回退到模板) | 5 | 8 | 6 | 2 | - |
| 沙箱执行失败 (代码解析正常但运行期出错) | 6 | 3 | 5 | 9 | 8 |

## 相对基线的提升

> 符号规则: **正号 = 优于基线**, 负号 = 劣于基线. 例如 `耗时 +20%` = 比基线快 20%, `耗时 -40%` = 比基线慢 40%.

- **text (累积)** 相对 text_v2 (合理基线): token(真BPE) -5.0%, 通信字符 -94.3%, 耗时 -23.2%, 本地检索次数 +0.0%, 消息数 +0.0%, 命中率 +0.0%
- **text + memory** 相对 text_v2 (合理基线): token(真BPE) -16.5%, 通信字符 -8.3%, 耗时 +0.7%, 本地检索次数 +70.0%, 消息数 +0.0%, 命中率 +80.0%
- **protocol (no memory)** 相对 text_v2 (合理基线): token(真BPE) +36.7%, 通信字符 +34.7%, 耗时 +35.0%, 本地检索次数 +0.0%, 消息数 -10.0%, 命中率 +0.0%
- **protocol (full)** 相对 text_v2 (合理基线): token(真BPE) +47.2%, 通信字符 +25.2%, 耗时 +47.6%, 本地检索次数 +70.0%, 消息数 -10.0%, 命中率 +80.0%


## 记忆复用准确性 (vs gold prior task ids)

| 模式 | scored | P@k | R@k | F1@k | MRR |
|---|---:|---:|---:|---:|---:|
| text + memory | 8/8 | 96.9% | 96.9% | 96.9% | 1.0000 |
| protocol (full) | 8/8 | 96.9% | 96.9% | 96.9% | 1.0000 |

每个任务在 `tasks/continuous_tasks.json` 里都标注了 `gold_prior_task_ids` (理论上应该被复用的前序任务). 分数把 task_id 通过当前 run 的 task→memory 映射翻译为 gold memory_ids, 与系统实际 `memory_refs` 求交集计算 P/R. 冷启动任务(无 gold prior) 不计入分母. 评分在 **每任务 k = |gold_i| (R-precision / recall@R)** 下进行, 而非固定 k=3 — 否则 gold 集合大于检索预算的任务永远到不了 recall=1, gold 集合很小的任务永远到不了 precision=1, 头部数字就只反映数据集形状而非检索质量. **MRR 衡量 retrieve 列表第 1 名是不是 gold**, 1.0 意味着每次最相关的记忆都排在头部.


## 消融归因 (相对 text_v2 基线)

| 增量 | 字符 | token | 本地检索 | 记忆命中率 |
|---|---:|---:|---:|---:|
| +memory 单独贡献 (NL 不变) | -8.3% | -8.3% | +70.0% | 80.0% |
| +protocol 单独贡献 (memory 不变) | +34.7% | +34.7% | +0.0% | 0.0% |
| +protocol + memory 合计 | +25.2% | +25.2% | +70.0% | 80.0% |

两项单独收益叠加 +26.4% vs 合计 +25.2% — 合计低于叠加 +1.3%, 即合计小于纯线性叠加 (亚可加): 两机制在同一段上下文上的节省部分重叠, 不能简单相加.


## 结论

- **通信效率**: 结构化协议把 Agent 间长上下文压缩为动作/参数/结果/能力/引用, 字符与 token 节省显著.
- **非文本状态传递**: 128 维签名 count-sketch 向量 (多哈希分桶 + 字符 trigram/CJK 二元组子词特征 + sublinear TF 加权) 经 `multiprocessing.shared_memory` 跨进程引用; socket 只承载短 shm_name, 检索 worker 通过 `attach()` 按名读出向量 (见 `shm_attach_count`), 不从原始 NL 文本重新编码.
- **共享记忆**: SQLite (WAL) 在 coordinator/retriever/summarizer 三个进程之间安全并发, 后续任务在标签和语义相似度上命中前序记忆.
- **真实 IPC 成本**: protocol_ipc 模式可被 `ps -ef | grep worker` 与 `ls /dev/shm` 直接观察, 不是同进程函数调用伪装的"协作".

本报告由 `scripts/run_benchmark.py --mode all --repeat N` 自动生成.
