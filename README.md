# MAS-LiteBus

面向多智能体协作的低开销通信、非文本状态传递与共享记忆原型系统。

本项目实现了赛题要求的完整可运行原型：

- 4 个 Agent 协作：Planner、Retriever、Executor、Summarizer。
- 同时支持六种协作模式 (覆盖 2×2 消融 + IPC 真实落地)：
  - `text` — 文本累积上下文基线 (最坏情况通信开销)
  - `text_v2` — 文本合理基线 (每步只传上一步产出)
  - `text_with_memory` — NL + 共享记忆 (消融: memory 单独贡献)
  - `protocol_no_memory` — 结构化协议 (消融: 协议单独贡献)
  - `protocol` — 结构化协议 + 共享记忆 (in-process)
  - `protocol_ipc` — 结构化协议 + 真实多进程 IPC + 共享内存: 4 个 Agent 在独立子进程, 协议消息走 AF_UNIX socket, embedding 向量通过 `multiprocessing.shared_memory` 跨进程传引用
- 使用哈希语义向量作为非文本中间状态，在 Agent 间通过 `state_ref` 或 `shm_name` 传递。
- 使用 SQLite (WAL) 共享记忆库，支持关键词、标签和语义相似度检索，跨进程并发读写。
- 内置 2 组关联连续任务，共 10 轮，并生成四模式对比报告。

## 快速运行

### 默认模式 (模板 Agent, 纯标准库, 离线评审)

跑全部六种模式, 每个重复 5 次取均值与标准差, 生成 6 列对比 + 消融归因 + 记忆准确性报告:

```bash
python scripts/run_benchmark.py --mode all --rounds 10 --repeat 5
```

### LLM 模式 (真 BPE token 计数)

把每个 Agent 都接到本地 Ollama (推荐 `llama3:8b`), 用真 LLM tokenizer 报回的 `prompt_tokens` / `completion_tokens` 作为通信效率证据:

```bash
# 一次性: 装 Ollama 并 pull 模型
~/.local/bin/ollama serve &       # 后台跑 Ollama, 监听 127.0.0.1:11434
~/.local/bin/ollama pull llama3:8b

# 跑 LLM 基准
python scripts/run_benchmark.py --mode all --rounds 10 --llm ollama --llm-model llama3:8b
```

只跑一种模式 (排障或单独基线):

```bash
python scripts/run_benchmark.py --mode protocol_ipc --rounds 10
```

运行后会在 `outputs/` 下生成**三份独立报告** (按口径拆分, 避免不公平对比):

- `benchmark_offline.md` — 5 个非 IPC 模式, 确定性模板 Agent, 评审离线可复测
- `benchmark_llm.md` — 5 个 LLM 模式 (通过 Ollama llama3:8b), 真实 BPE token 计数
- `benchmark_ipc.md` — `protocol` vs `protocol_ipc` 专项, 看跨进程 IPC 的真实开销
- 同步的 `benchmark_summary_{offline,llm,ipc}.json` 包含原始 metrics
- `benchmark_report.md` + `benchmark_summary.json` 是兼容旧版的合并视图
- `memory_<mode>.sqlite3` — 每种模式一份独立记忆库, 跨任务复用

报告拆分是为了回应一个常见的质疑: 把走 LLM 调用的模式 (耗时秒级) 与不走 LLM 的 `protocol_ipc` (耗时毫秒级) 放在同一张表上比 latency 是不公平的, 拆开后每张表内的列都使用相同的执行路径.

## 测试

```bash
python -m unittest discover -s tests
```

## 项目结构

```text
mas_litebus/
  agents/      Agent 实现 (Planner / Retriever / Executor / Summarizer)
  runtime/     in-proc 协议运行时 (engine.py) 与跨进程 IPC 运行时 (ipc_engine.py)
  ipc/         AF_UNIX socket bus + multiprocessing.shared_memory 状态池
  llm/         LLMBackend (Ollama) + prompt 模板 + 容错 JSON 解析
  sandbox/     CodeAct Executor 沙箱 (subprocess + setrlimit + timeout)
  state/       哈希语义向量 + 状态对象
  memory/      SQLite (WAL) 共享记忆存储与检索
  eval/        指标 / 评测 / 6 列对比报告 / 记忆准确性 (P@k, R@k, F1, MRR; k=|gold|)
tasks/         10 轮连续任务
scripts/       命令行入口
docs/          设计文档、部署文档、实验报告、演示脚本
tests/         单元测试 (核心 + IPC)
```

## 平台要求

| 模式 | Linux (openEuler / Ubuntu) | macOS | Windows |
|---|:---:|:---:|:---:|
| `text` / `text_v2` / `text_with_memory` | ✓ | ✓ | ✓ |
| `protocol_no_memory` / `protocol` | ✓ | ✓ | ✓ |
| `protocol_ipc` (Unix domain socket + POSIX shm) | ✓ | △ 部分 | ✗ |
| `--llm ollama` (本地 Ollama HTTP) | ✓ | ✓ | ✓ |
| `tests/test_ipc.py` | ✓ | △ | ✗ |
| `--mode all` / `--mode ablation` (含 protocol_ipc) | ✓ | △ | ✗ |

`protocol_ipc` 模式依赖三项 Linux/POSIX 特性, 在 Windows 上不可用:

- `socket.AF_UNIX` — Unix domain socket (Windows 10+ 理论支持但 Python `multiprocessing` worker 路径不完整)
- `multiprocessing.get_context("fork")` — fork 启动方式 Windows 没有
- `multiprocessing.shared_memory` + `/dev/shm` — POSIX 命名共享内存

代码在非 Linux/macOS 平台**会在 `IPCMultiAgentRuntime.__init__` 直接抛 RuntimeError**, 不会到运行时才崩. 项目最终交付目标是 **openEuler 24.03-LTS-SP3**, 评审环境就是 Linux, 不存在 Windows 兼容性需求.

## openEuler 适配

项目核心仅依赖 Python 标准库。评审环境只需安装 Python 3.9+ 即可运行，推荐 Python 3.11。`docs/openeuler_verification.md` 给出在 openEuler 24.03 上完整的部署 + 运行 checklist, 仓库根还提供 `Dockerfile.openeuler` 让评审在任意 Linux 上 `docker run` 复现.

