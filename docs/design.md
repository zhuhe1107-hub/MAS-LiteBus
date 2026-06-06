# MAS-LiteBus 系统设计文档

## 1. 目标

MAS-LiteBus 面向多智能体协作中的系统层机制，验证三件事：

1. 使用结构化协议降低 Agent 间自然语言通信开销。
2. 使用 embedding 向量和状态引用实现非文本中间状态传递。
3. 使用共享记忆模块沉淀并复用跨任务经验。

系统同时支持纯文本协作模式和结构化协议协作模式，可在相同 10 轮连续任务上进行对比实验。

## 2. 架构

```text
MultiAgentRuntime
  |
  +-- PlannerAgent
  +-- RetrieverAgent
  +-- ExecutorAgent
  +-- SummarizerAgent
  |
  +-- ProtocolBus
  +-- StateStore
  +-- SharedMemoryStore
  +-- Evaluation Metrics
```

核心源码：

- `mas_litebus/runtime/engine.py`：多 Agent 运行时。
- `mas_litebus/runtime/protocol.py`：结构化通信协议。
- `mas_litebus/runtime/bus.py`：协议总线和通信统计。
- `mas_litebus/state/embedding.py`：哈希语义向量与状态池。
- `mas_litebus/memory/store.py`：SQLite 共享记忆库。
- `mas_litebus/eval/benchmark.py`：双模式评测。

## 3. Agent 设计

系统包含 4 个 Agent：

| Agent | 职责 |
|---|---|
| PlannerAgent | 任务拆解、调度计划、记忆复用决策 |
| RetrieverAgent | 本地证据检索、共享记忆检索、生成检索状态向量 |
| ExecutorAgent | 工具执行、CodeAct 风格 Python 片段、产物生成 |
| SummarizerAgent | 汇总结论、提取策略、写入共享记忆 |

每个 Agent 都暴露能力描述，协议模式下通过 `handshake` 消息上报。

## 4. 结构化通信协议

协议消息包含：

- `action`：动作类型。
- `params`：输入参数。
- `result`：返回结果。
- `capability_required`：能力需求或能力描述。
- `state_refs`：非文本状态引用。
- `memory_refs`：共享记忆引用。

示例：

```json
{
  "msg_id": "msg-xxx",
  "task_id": "A1",
  "from": "retriever",
  "to": "executor",
  "action": "retrieve.result",
  "params": {
    "query": "部署 Python Web 服务",
    "top_k": 3
  },
  "result": {
    "items": [
      {
        "title": "openEuler Python service deployment",
        "tags": ["openEuler", "Python", "deployment"]
      }
    ]
  },
  "state_refs": ["state-xxx"],
  "memory_refs": ["mem-xxx"]
}
```

## 5. 非文本状态传递

系统使用 `HashEmbedding` 将任务、证据和总结转为固定维度向量。向量不是通过自然语言长文本透传，而是存入 `StateStore`，Agent 消息只传递 `state_id`。

状态格式：

```json
{
  "state_id": "state-xxx",
  "producer": "retriever",
  "type": "embedding",
  "dim": 128,
  "dtype": "float32",
  "size_bytes": 512
}
```

生成方式（签名 count-sketch，纯标准库、确定性、无需模型下载）：

1. 使用正则切分英文词、数字和中文单字，并归一化首尾标点（`world.` → `world`）。
2. **多哈希分桶**：每个整词用一份 BLAKE2b 摘要切出 k=2 个互不相交的 5 字节片，映射到 k 个独立的桶并带 ±1 符号（count-sketch），相比单桶签名哈希大幅降低无关词碰撞成同一向量的概率。
3. **子词特征**：对 ASCII 词追加字符三元组（`#run#` → `#ru`/`run`/`un#`），对相邻中文字追加二元组（`部署`/`脚本`），让 `run~running`、`部署脚本~部署文档` 这类近义/形近串获得非零相似度。
4. **sublinear TF 加权**（`1+log(tf)`）+ 小型停用词降权（IDF 近似），再做 L2 归一化。

后续使用：

- 与共享记忆向量计算余弦相似度。
- 作为下游 Agent 选择上下文的非文本状态引用。
- 统计状态传递次数和字节规模。

## 6. 共享记忆

共享记忆存储在 SQLite 中，每条记忆包含：

- `memory_id`
- `source_agent`
- `created_at`
- `task_topic`
- `summary`
- `tags`
- `evidence`
- `vector`
- `reuse_count`

支持：

- 关键词检索
- 标签检索
- 语义相似度检索

协议模式会在任务开始时生成任务 embedding，并执行共享记忆检索。命中记忆后，Planner 和 Retriever 会通过 `memory_refs` 复用历史经验。当命中不少于 2 条记忆时，系统会跳过本地语料重复检索，体现跨任务复用带来的计算节省。

## 7. 四模式对比

系统支持四种协作模式, 共用同一套 Agent 实现和同一套 10 轮任务, 通过运行时层差异制造可对比条件:

| 模式 | 通信媒介 | 状态传递 | 记忆复用 | 进程拓扑 |
|---|---|---|---|---|
| `text` | NL, **累积全部上下文** | 无 | 无 | 单进程函数调用 |
| `text_v2` | NL, 每步只传上一步产出 | 无 | 无 | 单进程函数调用 |
| `protocol` | 紧凑 JSON `to_json(separators=(",", ":"))` | `state_id` 引用 in-proc dict | 启用 | 单进程函数调用 |
| `protocol_ipc` | JSON over AF_UNIX socket (4B 长度头) | `shm_name` 引用 POSIX 共享内存 | 启用 | 1 coordinator + 4 worker 独立子进程 |

报告把 `text_v2` 作为基线 (而不是 `text` 累积基线), 以便答辩时能解释"协议本身的结构化收益"而非"刻意做差的文本基线带来的虚高"。

## 8. 跨进程协议 + 共享内存状态 (protocol_ipc)

`protocol_ipc` 模式把协议总线落到真实的多进程系统机制上:

### 8.1 进程拓扑

```text
                 ┌────────────────────────────────────┐
                 │ Coordinator Process (runtime)      │
                 │ - 任务编排, Metrics, 共享记忆写入 │
                 └──┬─────┬─────┬─────┬──────────────┘
                    │     │     │     │   AF_UNIX SOCK_STREAM
              ┌─────▼─┐ ┌─▼──┐ ┌▼───┐ ┌▼────────┐
              │planner│ │retr│ │exec│ │summarizer│
              └───────┘ └────┘ └────┘ └─────────┘
                              │     │
                              └──┬──┘
                                 │  POSIX shm (/dev/shm)
                          ┌──────▼──────┐
                          │ state pool  │
                          │ float32 ×128│
                          └─────────────┘
```

- Worker 启动方式: `multiprocessing.get_context("fork").Process(target=agent_worker_main, ...)`. Coordinator 通过 ready 文件等待 worker 完成 `bind+listen`, 再 connect.
- 每个 worker 独占一个 socket 路径 `/tmp/mas_litebus_ipc_<rand>/<agent>.sock`, 与 coordinator 1:1 长连接.
- Coordinator 中心化调度, 没有 agent-to-agent P2P, 简化 metrics 收集与故障定位.

### 8.2 协议帧格式

```text
[ 4 字节 big-endian uint32 长度 N ][ N 字节 UTF-8 JSON ]
```

JSON 内容字段与 in-process 协议模式一致 (`action / params / result / capability_required / state_refs / memory_refs / ...`), 由 `mas_litebus/ipc/socket_bus.py` 的 `encode_frame` / `recv_framed` 实现.

### 8.3 非文本状态传递

embedding 向量 (128 维 float32, 512 字节) 不经过 socket, 而是:

1. 生产方 (coordinator 或 retriever/summarizer worker) 在 `multiprocessing.shared_memory` 创建一个命名块 `mas_state_<uuid16>`, 写入 `array.array('f', vec).tobytes()`.
2. 协议消息只携带短字符串 `shm_name` (~20 字节) 作为引用.
3. **消费方真的按名 attach**: coordinator 把 query embedding 的 `shm_name` 随 retrieve 请求发给 retriever worker, worker 用 `SharedMemory(name=...)` attach 读出 float32 向量, 作为本地语料**语义排序**的查询键, 而**不是**从收到的 NL 文本重新 encode. 每个任务一次跨进程零拷贝读, 计入 `shm_attach_count` (10 轮 = 10 次, 不再是测试专用数字).
4. Coordinator 维护 `task_id → [shm_names]`, 任务结束时统一 `unlink`.
5. Coordinator 在 fork worker **之前**调用 `resource_tracker.ensure_running()`, 让所有 worker 继承同一个 resource_tracker; worker 创建的块用 `track=False` 交还所有权, 由 coordinator 统一 `unlink`, 避免 worker 退出时误删或重复清理尚未消费的块.

这就是赛题要求的"非文本中间状态在 Agent 间直接交换": socket 上只跑 ~20 字节的引用, 实际 512 字节向量本体留在 `/dev/shm`, 评审现场可用 `ls /dev/shm` 验证, 且 `shm_attach_count` 证明 worker 确实跨进程读取了它而非重算.

### 8.4 共享记忆并发

`SharedMemoryStore.__init__` 启用 SQLite WAL 模式. coordinator (memory.search) 与 summarizer worker (memory.write) 在不同进程对同一 .sqlite3 并发读写; WAL 保证读不阻塞写, 写串行化.

### 8.5 评测口径

`protocol_ipc` 模式与 `protocol` 模式的 `message_count` / `state_transfer_count` / `state_bytes` 完全对齐, 证明协议层结构化收益没有因 IPC 重构而改变; `protocol_chars` 仅相差 <1% (IPC 握手帧额外携带 `worker_pid` 字段且 `task_id` 标签不同), 不影响结论. 多出的指标:

- `ipc_send_count`, `ipc_recv_count`, `ipc_bytes_sent` — 包含 4 字节长度头的实际 socket 流量.
- `ipc_round_trip_us_sum`, `ipc_round_trip_avg_us` — coordinator 视角的请求-响应往返延迟.
- `shm_alloc_count`, `shm_peak_bytes` — POSIX 共享内存的分配次数和峰值占用.

## 9. LLM 接入 (CodeAct + 真 BPE token 计数)

为了让"通信效率"从字符估算变成 LLM 真实 token 数, 项目内置可选 LLM 后端:

### 9.1 模块结构

```text
mas_litebus/llm/
  base.py        LLMBackend ABC + LLMResponse (prompt_tokens / completion_tokens / latency_ms)
  ollama.py      Ollama HTTP /api/chat 实现, 解析 prompt_eval_count + eval_count 为真 BPE 数
  prompts.py     每个 Agent 两套 prompt: text 模式嵌入 NL, protocol 模式嵌入紧凑 JSON
  parse.py       容忍 markdown 围栏 / 尾逗号的 JSON 抽取, 失败回退到模板
mas_litebus/sandbox/
  runner.py      subprocess + resource.setrlimit + wall-clock timeout, Executor CodeAct 用
```

### 9.2 双形态 Agent

每个 Agent 构造时接收可选 `llm: LLMBackend | None`:

- `llm=None` (默认): 走原确定性模板, 兼容 47 个单元测试与无网评审环境.
- `llm=OllamaBackend(...)`: 每轮任务每个 Agent 一次 LLM 调用, 真 BPE token 累加进 `Metrics.llm_prompt_tokens / llm_completion_tokens`.

LLM 解析失败时自动回退到模板, 累加 `metrics.llm_parse_failures`, 流水线不中断.

### 9.3 文本 vs 协议在 LLM 视角下的差异

赛题最核心命题"协议比 NL 更省 token"在这一层被字面验证:

- text 模式: Agent N 的 LLM prompt 嵌入**累积 NL 上下文** (planner_text + retriever_text + executor_text + ...).
- protocol 模式: Agent N 的 LLM prompt 只嵌入**紧凑 JSON 结构** (前一步 result + state_refs + memory_refs).

两种模式下 LLM 输出 schema 相同 (统一 JSON), 差异完全来自输入端. 实测 llama3:8b 10 轮: `protocol (full)` 相对 `text_v2` prompt token 16329 → 8620 = **47.2% 节省** (total token 同为 47.2%).

### 9.4 CodeAct 沙箱

Executor 走 CodeAct: 把 Python 代码投到 `sandbox/runner.py` 的子进程沙箱执行。LLM 模式下代码由 LLM 生成；**离线模板模式下确定性的 CSV 分析代码也走同一个子进程沙箱** (自包含片段), 因此评审无网跑默认模式时也能看到沙箱被真实触发 (`sandbox_ok`)。

隔离手段:

- 独立 `python3` 子进程, 工作目录临时 tmpdir
- `RLIMIT_CPU` 软 4s / 硬 5s — **软<硬**, 使 `SIGXCPU` 处理器能在硬限 `SIGKILL` 前优雅 `exit(124)` (否则只会拿到 -9)
- `RLIMIT_AS=512MB` (给解释器启动留余量) + `RLIMIT_NOFILE=64` + `RLIMIT_NPROC` (best-effort 防 fork 炸弹)
- 父进程 `subprocess.timeout=5s` 墙钟二次兜底
- Linux 上注入一个 (可绕过的) socket 拒绝桩, 降低意外出网概率
- 子进程崩溃 / 超时不影响 coordinator
- `resource` 模块按平台守卫, 缺失或某项 rlimit 不支持时静默跳过, 不崩

**隔离边界 (诚实声明)**: 这是**资源与崩溃隔离**, 不是安全沙箱 — 没有 seccomp / namespace / chroot / 独立 UID, 因此**不阻止读取宿主文件系统** (片段仍可 `open('/etc/passwd')`), socket 拒绝桩也可被绕过。运行真正不可信的对抗代码需在此基础上加上述内核级隔离。沙箱运行期失败 (语法错误 / 超时 / OOM) 计入独立的 `metrics.sandbox_failures` (与"LLM 输出格式失败" `llm_parse_failures` 区分), 并自动回退到模板逻辑, 流水线不中断。

回应赛题"鼓励"列表的 "**CodeAct 模式 + 轻量沙箱**" 项.

