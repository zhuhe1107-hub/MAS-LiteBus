# 实验报告

## 1. 实验目的

比较 6 种 Agent 协作模式在相同 10 轮连续任务下的通信开销、状态传递成本、记忆复用率和实际耗时. 通过 2×2+2 设计 (协议/NL × memory/no-memory + IPC 真实跨进程变体) 把不同机制的贡献拆开归因:

| 模式 | 通信 | memory | 进程 |
|---|---|---|---|
| `text` | NL 累积上下文 | ✗ | in-proc |
| `text_v2` | NL 每步独立 | ✗ | in-proc |
| `text_with_memory` | NL 每步独立 | ✓ | in-proc |
| `protocol_no_memory` | 结构化 JSON | ✗ | in-proc |
| `protocol` | 结构化 JSON | ✓ | in-proc |
| `protocol_ipc` | 结构化 JSON over AF_UNIX | ✓ | 1 coord + 4 worker 真实进程 |

`text_v2` 是主基线 (合理 NL). `text` 用作"如果系统不做任何上下文收敛"的最坏对照. 中间四种以 `text_v2` 为零点, 用消融把协议结构性收益和记忆复用收益拆开. `protocol_ipc` 用来证明把 in-proc 协议落地到真实多进程 + 共享内存后, 协议结构性收益没有衰减, 多出的耗时是跨进程系统调用代价.

## 2. 实验任务

实验使用 `tasks/continuous_tasks.json` 中的 10 轮任务：

- A1-A5：openEuler Python Web 服务部署链。
- B1-B5：CSV 数据分析链。

两组任务均包含规划、检索、执行、总结和记忆写入过程，且后续任务可复用前序任务中的执行策略、报告模板和排障经验。

## 3. 指标

主指标 (4 种模式都有):

| 指标 | 含义 |
|---|---|
| Agent 消息数 | 业务消息 + 握手消息总数 |
| 通信字符数 | 文本字符数 或 协议 JSON 字符数 |
| 估算 token | 按字符数 / 1.8 粗估 |
| 非文本状态传递次数 | 协议消息携带 `state_refs` 的总次数 |
| 状态字节数 | 被引用状态的累计字节规模 |
| 总耗时 | 完成全部任务的端到端耗时 |
| 本地语料检索次数 | 实际触发了 `_simulate_local_index_scan` 的任务数 |
| 记忆命中率 | 共享记忆检索命中 ≥1 条的任务比例 |

`protocol_ipc` 专属指标:

| 指标 | 含义 |
|---|---|
| `ipc_send_count` / `ipc_recv_count` | 跨进程帧数 |
| `ipc_bytes_sent` | AF_UNIX socket 实际出向字节 (含 4B 长度头) |
| `ipc_round_trip_avg_us` | coordinator 视角的单次请求-响应延迟 |
| `shm_alloc_count` | POSIX 共享内存块分配次数 |
| `shm_peak_bytes` | 同一时刻 /dev/shm 中本应用占用的字节峰值 |

## 4. 运行方式

跑全部 6 个模式, 每个重复 5 次取均值与标准差:

```bash
python scripts/run_benchmark.py --mode all --rounds 10 --repeat 5
```

`--repeat` 控制每个模式独立重跑次数, 每次跑都先清空对应 SQLite 文件以保证起点一致. 统计口径: 计数类指标显示 `mean ± 样本标准差(n-1)` (Bessel 修正, 不低估小样本方差), 总耗时显示 `mean ± 95% 置信区间半宽` (t 分布), 记忆准确性也按每次 repeat 计算再取 `mean ± std`.

## 4.1 记忆复用准确性

`tasks/continuous_tasks.json` 每个任务都标注了 `gold_prior_task_ids` — 即理论上应该被复用的前序任务集合. 跑完后, `mas_litebus/eval/accuracy.py` 把 task_id 通过 task→memory 映射翻译为 gold memory_ids, 与系统实际 `memory_refs` 求交集计算:

- **Precision@k**: 取检索列表前 k 名, 其中命中 gold 的比例
- **Recall@k**: gold 集合中被前 k 名检索到的比例
- **F1@k**: P 和 R 的调和平均
- **MRR**: 检索结果列表中, 第一个 gold memory 命中的倒数排名 (1.0 = 永远第一位就是 gold)

**关键: k 取每个任务自己的 `|gold_i|` (即 R-precision / recall@R), 而非固定 k=3.** 本数据集 gold 集合大小不一 (`A5`/`B4` 各 4 条, `B5` 5 条), 若固定 k=3, 这些任务的 Recall 数学上永远到不了 1.0, 而 gold 只有 1 条的任务 (`A2`/`B2`) 的 Precision 永远到不了 1.0 — 头部数字就只反映"数据集形状 vs 检索预算"而非真实检索质量. 按 `|gold_i|` 评估去掉了这个结构性天花板, 因此一个把所有应复用记忆都排到前列的系统能拿到 P=R=F1=MRR=1.0. 检索预算 `MEMORY_TOP_K` 也相应设为 5 (覆盖最大 gold 集), 让 Recall 有触顶的可能.

这一指标只对启用 memory 的模式 (`text_with_memory` / `protocol` / `protocol_ipc`) 计算; 冷启动任务 (`A1`/`B1` 无前序) 不计入分母.

## 5. 结果

运行后查看：

```text
outputs/benchmark_report.md
outputs/benchmark_summary.json
```

报告与汇总 JSON 由 `mas_litebus/eval/report.py` 自动生成, 避免手填导致不可复现.

## 6. 分析口径

### 6.1 协议结构化收益 (protocol vs text_v2)

- 协议消息只传动作 / 参数 / 结果 / 能力 / state_refs / memory_refs, 字符与 token 明显低于 NL.
- embedding 走 `state_id` (in-proc) 或 `shm_name` (IPC), 不在消息体里铺开向量内容.

### 6.2 共享记忆复用收益 (protocol vs text_v2)

- protocol 与 protocol_ipc 都做了 `memory.search`. 当命中 ≥ 2 条记忆时 (`engine.py` / `ipc_engine.py` 中 `skip_local = len(memory_refs) >= 2`), 跳过本地语料 BLAKE2b 扫描.
- text / text_v2 模式不复用记忆 (`use_memory=False`), 因此每次都重跑本地扫描.

### 6.3 IPC 真实成本 (protocol_ipc vs protocol)

- `protocol_ipc` 与 in-proc `protocol` 模式的 `message_count` / `state_transfer_count` / `state_bytes` 完全对齐, 证明协议层收益没有因 IPC 重构而衰减; `protocol_chars` 仅相差 <1% (IPC 握手帧额外携带 `worker_pid` 且 `task_id` 标签不同), 不影响结论.
- 多出的耗时来自 socket 系统调用 + 共享内存 attach/detach + fork 子进程的固定开销, 是真实分布式系统该付的代价, 不能等同于 in-proc 模式的"理论延迟".

### 6.4 答辩可被质疑的点 (主动声明)

- 文本基线 (`text` 模式) 用累积上下文拼接, 通信开销被刻意放大. 真实多 Agent 系统通常会做某种程度的上下文收敛, 因此应主要参考 `text_v2` 与 `protocol` 的对比.
- `memory_hit_rate` 本身只衡量"是否找到至少一条相似度 ≥ 阈值的历史记忆", 不衡量找回的是否正确. 因此**准确性以 §4.1 的 P@k/R@k/F1@k/MRR (对 `gold_prior_task_ids` 的 ground-truth 评估) 为准**, `memory_hit_rate` 仅作召回触发率的辅助信号.

## 7. LLM 接入 (真实 token 计数)

为了避免"系统层数据全是模板自圆其说"的质疑, 项目内置 LLM 接入开关:

```bash
python scripts/run_benchmark.py --mode all --llm ollama --llm-model llama3:8b --rounds 10
```

实现位于 `mas_litebus/llm/`:

- `base.py`: `LLMBackend` ABC + `LLMResponse` (含 `prompt_tokens` / `completion_tokens` / `latency_ms`)
- `ollama.py`: 调本地 Ollama HTTP `/api/chat`, 解析 `prompt_eval_count` / `eval_count` 作为真实 BPE token 数
- `prompts.py`: 每个 Agent 两套 prompt — `mode="text"` 嵌入累积 NL, `mode="protocol"` 嵌入紧凑 JSON
- `parse.py`: 容忍 markdown 围栏 / 尾逗号的 JSON 抽取, 失败时回退到模板

每个 Agent 构造时可选 `llm: LLMBackend | None`:

- `llm=None` (默认): 走原确定性模板, 兼容现有 47 个单元测试和无网评审环境.
- `llm=OllamaBackend(...)`: 每轮任务每个 Agent 发起一次 LLM 调用, 把真 BPE token 累加进 `Metrics.llm_prompt_tokens` / `llm_completion_tokens`.

### 7.1 真实 token 数据 (llama3:8b, 1 次 10 轮任务)

| 模式 | LLM prompt tokens (真 BPE) | LLM completion tokens | 单次平均延迟 ms | 总耗时 s |
|---|---:|---:|---:|---:|
| text (累积) | 17767 | 5622 | 3304 | 132.8 |
| text_v2 (合理基线) | 16329 | 5947 | 2678 | 107.9 |
| text + memory | 20348 | 5607 | 3321 | 107.1 |
| protocol (no memory) | 10148 | 3949 | 1736 | 70.1 |
| **protocol (full)** | **8620** | **3137** | **1687** | **56.5** |

**protocol 相对 text_v2 的真实 prompt token 节省: 16329 → 8620 = 47.2%** (total token 22276 → 11757 同为 47.2%). 数字由 `outputs/benchmark_llm.md` 自动生成, 与表格同源.

这是赛题 "通信效率: 相比纯文本协作的 **token 节省效果**" 的字面回答 — 用 Ollama 报回的真 tokenizer 计数, 不是 `chars/1.8` 估算.

### 7.2 Executor 沙箱

Executor 走 CodeAct, 把 Python 片段投到 `mas_litebus/sandbox/runner.py` 的 subprocess 沙箱执行。LLM 模式下片段由 LLM 生成; **离线模板模式下确定性 CSV 分析代码也走同一个子进程沙箱**, 所以无网评审跑默认模式也能看到沙箱被真实触发:

- 独立 Python 子进程, 工作目录在临时 tmpdir
- `resource.setrlimit`: CPU 软 4s / 硬 5s (软<硬 让 SIGXCPU 处理器优雅 `exit(124)` 而非 -9) + 地址空间 512 MB + 文件描述符 64 + `RLIMIT_NPROC` best-effort 防 fork 炸弹
- 父进程加 `subprocess.timeout=5s` 墙钟兜底
- Linux 上注入 (可绕过的) socket 拒绝桩, 降低意外出网概率; `resource` 按平台守卫

**隔离边界 (诚实声明)**: 仅资源/崩溃隔离, **不是安全沙箱** — 无 seccomp/namespace/chroot, 不阻止读取宿主文件系统, socket 桩可绕过。运行真正不可信代码需另加内核级隔离。

沙箱**运行期**失败 (语法错误 / 超时 / OOM) 计入独立的 `metrics.sandbox_failures` (与统计"LLM 输出 JSON 格式不规范"的 `llm_parse_failures` 严格区分), 并自动回退到 `_template_execute`, 流水线不崩.

### 7.3 IPC + LLM 暂未整合

`protocol_ipc` 模式目前不接 LLM (报告里 LLM 行显示 "-"). 原因: worker 子进程通过 `fork()` 启动, 当时父进程的 `httpx.Client` 状态会被复制, 多 worker 同时往 Ollama 发请求容易触发连接池竞争. 让 worker 各自起新 client 是直接做法, 但需重写 worker 启动流程. 这是后续工作; 当前 IPC 模式跑确定性 Agent, 用来证明跨进程协议机制本身能跑.

