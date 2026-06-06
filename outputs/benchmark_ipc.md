# MAS-LiteBus Benchmark — IPC Focus (protocol vs protocol_ipc)

本报告专门对比 **in-process protocol** 和 **multi-process protocol_ipc** 两种模式 (均使用确定性模板 Agent, 排除 LLM 噪声). 基线为 `protocol` (而非 text_v2), 因为这里想看的是「IPC 带来的纯系统调用开销」, 不是「协议相对 NL 的收益」. 看点: 协议层指标 (`state_transfer_count` / `state_bytes` / `message_count`) 与 in-proc 完全对齐, **协议结构性收益不受 IPC 重构影响**; `protocol_chars` 仅相差 <1% (IPC 握手帧额外携带 worker_pid 字段且 task_id 标签不同), 不影响结论; 多出的延迟完全是 Unix socket + fork + POSIX shm 系统调用代价.

_(每模式重复运行 3 次; 计数类指标显示 mean ±样本标准差(n-1), 总耗时显示 mean ±95% 置信区间半宽 (t 分布))_

## 多模式对比

| 指标 | protocol (full) | protocol + IPC |
|---|---:|---:|
| Agent 消息数 | 44 | 44 |
| 通信字符数 (text_chars 或 protocol_chars) | 17661 | 17768 |
| 估算 token (chars / 1.8) | 9812 | 9871 ± 21.9 |
| 非文本状态传递次数 | 40 | 40 |
| 状态字节数 (累计) | 25600 | 25600 |
| 总耗时 (秒) | 0.591441 ±0.112197 | 0.694328 ±0.069507 |
| 记忆检索次数 | 10 | 10 |
| 记忆命中率 | 90.0% | 90.0% |
| 本地语料检索次数 | 2 | 2 |
| **--- IPC 专属指标 ---** | — | — |
| IPC 发送帧数 | - | 44 |
| IPC 接收帧数 | - | 44 |
| IPC 出向字节数 (含 4B 长度头) | - | 47761 ± 635.7 |
| IPC 单次往返平均 (μs) | - | 10980.2 ± 341.7 |
| shm 分配次数 (POSIX) | - | 30 |
| shm 峰值字节 | - | 1536 |
| 沙箱执行失败 (代码解析正常但运行期出错) | 0 | 0 |

## 相对基线的提升

> 符号规则: **正号 = 优于基线**, 负号 = 劣于基线. 例如 `耗时 +20%` = 比基线快 20%, `耗时 -40%` = 比基线慢 40%.

- **protocol + IPC** 相对 protocol (full): token(估算) -0.6%, 通信字符 -0.6%, 耗时 -17.4%, 本地检索次数 +0.0%, 消息数 +0.0%, 命中率 +0.0%


## 记忆复用准确性 (vs gold prior task ids)

| 模式 | scored | P@k | R@k | F1@k | MRR |
|---|---:|---:|---:|---:|---:|
| protocol (full) | 8/8 | 100.0% | 100.0% | 100.0% | 1.0000 |
| protocol + IPC | 8/8 | 100.0% | 100.0% | 100.0% | 1.0000 |

每个任务在 `tasks/continuous_tasks.json` 里都标注了 `gold_prior_task_ids` (理论上应该被复用的前序任务). 分数把 task_id 通过当前 run 的 task→memory 映射翻译为 gold memory_ids, 与系统实际 `memory_refs` 求交集计算 P/R. 冷启动任务(无 gold prior) 不计入分母. 评分在 **每任务 k = |gold_i| (R-precision / recall@R)** 下进行, 而非固定 k=3 — 否则 gold 集合大于检索预算的任务永远到不了 recall=1, gold 集合很小的任务永远到不了 precision=1, 头部数字就只反映数据集形状而非检索质量. **MRR 衡量 retrieve 列表第 1 名是不是 gold**, 1.0 意味着每次最相关的记忆都排在头部. (多次重复显示 mean ±std)



## IPC 侧观察

- 共 44 次 send + 44 次 recv, 单次往返均值 10980.2 μs.
- POSIX 共享内存分配 30 次, 峰值 1536 bytes (同一时刻只持有一个任务的 query/retr/sum 三个块).
- 协议 JSON 通过 4 字节长度头 + UTF-8 帧在 AF_UNIX 上交换; embedding 向量通过 shm_name 传引用, 不经过 socket 序列化, 因此 ipc_bytes_sent 不含向量本体.
- protocol_ipc 与 in-proc protocol 模式的 message_count / state_transfer_count / state_bytes 完全对齐, 协议结构性收益保留; 多出的耗时来自跨进程系统调用, 是真实分布式场景的代价.

## 结论

- **通信效率**: 结构化协议把 Agent 间长上下文压缩为动作/参数/结果/能力/引用, 字符与 token 节省显著.
- **非文本状态传递**: 128 维签名 count-sketch 向量 (多哈希分桶 + 字符 trigram/CJK 二元组子词特征 + sublinear TF 加权) 经 `multiprocessing.shared_memory` 跨进程引用; socket 只承载短 shm_name, 检索 worker 通过 `attach()` 按名读出向量 (见 `shm_attach_count`), 不从原始 NL 文本重新编码.
- **共享记忆**: SQLite (WAL) 在 coordinator/retriever/summarizer 三个进程之间安全并发, 后续任务在标签和语义相似度上命中前序记忆.
- **真实 IPC 成本**: protocol_ipc 模式可被 `ps -ef | grep worker` 与 `ls /dev/shm` 直接观察, 不是同进程函数调用伪装的"协作".

本报告由 `scripts/run_benchmark.py --mode all --repeat N` 自动生成.
