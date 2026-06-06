# 演示视频脚本 (建议 4-5 分钟)

目标：用可现场复现的命令证明 MAS-LiteBus 不是工作流编排的"假大空"，而是落地了
**结构化协议通信 + 非文本跨进程状态 + 共享记忆复用 + CodeAct 沙箱**四个系统层机制，
并且每个机制都有可被评审亲手验证的客观证据。

录制环境：openEuler 24.03（评审机）或任意 Linux。所有命令纯 Python 标准库，`requirements.txt` 为空。

---

## 0. 开场 (20s)

> "多智能体系统里，Agent 之间常常用整段自然语言互相透传上下文，token 开销巨大。
> MAS-LiteBus 把这条链路换成结构化协议 + 非文本状态引用 + 共享记忆，并用同一套基准
> 做 text vs protocol 双模式对比。下面每一项我都会给出能现场复现的证据。"

镜头：`README.md` 顶部的六种协作模式表 + 平台要求表。

---

## 1. 一键复现 + 报告口径拆分 (40s)

```bash
python3 -m unittest discover -s tests      # 47 个测试, ~4 秒, 全绿
python3 scripts/run_benchmark.py --mode all --rounds 10 --repeat 3
```

> "先跑 47 个单元测试全过。再跑全模式基准，每个模式重复 3 次取均值。
> 注意输出是**三份独立报告**——"

```bash
ls outputs/benchmark_*.md
# benchmark_offline.md  确定性模板, 离线可复现
# benchmark_llm.md      真 LLM (Ollama llama3:8b), 真 BPE token
# benchmark_ipc.md      protocol vs protocol_ipc 跨进程专项
```

> "为什么拆三份？因为把走 LLM 推理（秒级）和不走 LLM 的 IPC（毫秒级）放一张表比 latency
> 是不公平的。拆开后每张表内的列都走相同执行路径——这是主动避免的口径陷阱。"

---

## 2. 通信效率：估算 + 真 BPE 双证据 (50s)

镜头：`outputs/benchmark_offline.md` 的"相对基线的提升"小节。

> "模板模式下，protocol 相对合理基线 text_v2 字符与 token 节省 **+22.7%**，本地检索次数降
> **80%**。但模板数据可能被质疑'假'，所以我们接了真 LLM——"

```bash
cat outputs/benchmark_llm.md | grep -A6 "相对基线"
```

> "LLM 模式下 token 用的是 Ollama 报回的**真实 BPE 数**，不是 chars/1.8 估算。
> protocol 相对 text_v2 真 BPE 节省 **+47.2%**（prompt 16329 → 8620）。报告里
> token 那一列明确标了'真BPE'还是'估算'，口径透明。"

---

## 3. 非文本状态 + 真实跨进程 IPC (70s, 核心差异化)

> "重点来了。protocol_ipc 模式下，4 个 Agent 是**真的独立子进程**，协议消息走 AF_UNIX
> socket，embedding 向量走 POSIX 共享内存——这不是同进程函数调用伪装的'协作'。"

开两个终端。终端 A：

```bash
python3 scripts/run_benchmark.py --mode protocol_ipc --rounds 100
```

终端 B（运行时；注意 worker 是 `fork()` 出来的，cmdline 继承父进程，所以**不要** grep
`agent_worker_main`——用 `pgrep -fa run_benchmark` 才能看到它们）：

```bash
pgrep -fa run_benchmark        # 1 个 coordinator + 4 个 fork worker = 5 行, 各自独立 PID
ls /dev/shm | grep mas_state_  # 真实命名共享内存块 (mas_state_<uuid>)
```

> 注：模板模式下 10 个任务约 1.5 秒就跑完，live 窗口很短；最稳的客观证据是报告里的
> `shm_attach_count` / `ipc_send_count` 等指标（确定性、可复现），live 进程树是辅助。

跑完后看报告：

```bash
cat outputs/benchmark_ipc.md
```

> "看三个关键点：
> 一，`shm_attach_count` = 100——每个任务 retriever worker 都**按 shm_name 跨进程
> attach 读出查询向量**，作为语义键，而不是从收到的自然语言文本重新编码。这是真正的
> 零拷贝状态传递，不是账面数字。
> 二，`state_transfer_count` / `state_bytes` / `message_count` 与同进程 protocol 模式
> **完全对齐**，protocol_chars 只差 <1%（握手帧多带 worker_pid）——协议层收益不受 IPC
> 重构影响。
> 三，多出的耗时全是 socket + fork + shm 系统调用的真实分布式代价。
> 跑完 `ls /dev/shm` 应清零——生命周期管理干净。"

---

## 4. CodeAct 沙箱（含诚实边界）(40s)

> "Executor 走 CodeAct：把 Python 代码投到子进程沙箱执行。**离线模板模式下的 CSV 分析
> 也走同一个沙箱**，所以无网评审也能看到沙箱被真实触发。"

```bash
python3 -c "from mas_litebus.sandbox.runner import run_python as r; \
print('正常:', r('print(1+1)').stdout.strip()); \
print('网络:', r('import socket; socket.socket()').ok, '(拒绝)'); \
print('CPU超限退出码:', r('while 1: pass', timeout_sec=20, cpu_seconds=1).exit_code, '(124 优雅退出, 非 -9)')"
```

> "网络被拒、CPU 超限靠 SIGXCPU 优雅退出 124、还有 RLIMIT_AS/NPROC 防 OOM 和 fork 炸弹。
> 但我们**诚实声明边界**：这是资源与崩溃隔离，不是安全沙箱——没有 seccomp/namespace，
> 不阻止读文件系统。运行期失败单独计 `sandbox_failures`，和'LLM 输出格式失败'
> `llm_parse_failures` 严格区分，不混淆指标。"

---

## 5. 记忆复用准确性：ground-truth，不是'命中率' (35s)

镜头：`outputs/benchmark_offline.md` 的"记忆复用准确性"表。

> "很多系统只报'记忆命中率'——找到一条相似记忆就算命中，不管对不对。我们对
> `tasks/continuous_tasks.json` 里标注的 `gold_prior_task_ids`（理论上该复用的前序任务）
> 做 ground-truth 评估，按**每任务 k=|gold| 的 R-precision**算 P@k/R@k/F1@k/MRR——
> 避免固定 k=3 被数据集形状卡天花板。模板模式下系统把该复用的记忆全排到前列，
> P=R=F1=MRR=1.0；LLM 模式 ~96.9%。"

---

## 6. 工程严谨度 (25s)

> 快速带过：
> - 47 个单元测试（含 6 个真跨进程 IPC 测试）。
> - 多次重复跑：计数指标 mean ± 样本标准差(n-1)，耗时 mean ± 95% 置信区间。
> - `Dockerfile.openeuler` 基于官方 openEuler 24.03 镜像，`docker build` 即跑测试+基准。
> - 核心代码零第三方依赖，纯 Python 3.9+ 标准库。

---

## 7. 总结 (20s)

> "MAS-LiteBus 的每一个卖点都有客观证据：协议节省有真 BPE token 背书，非文本状态有
> `ps`/`ls /dev/shm`/`shm_attach_count` 三重可见性，沙箱有可现场触发的拦截，记忆复用有
> ground-truth 准确率。它是围绕 Agent 间通信、跨进程状态交换和记忆复用实现的**系统层
> 机制**，不是工作流编排。"

---

## 录制清单

- [ ] 提前 `ollama pull llama3:8b`（演示 LLM 模式时不要现场拉 4.7GB）
- [ ] 提前跑一次 `--mode all` 生成报告，录制时直接 `cat`，避免等待
- [ ] protocol_ipc 用 `--rounds 100` 让 `ps`/`ls /dev/shm` 有足够时间窗口被拍到
- [ ] 终端字号调大，`ls /dev/shm | grep mas_state_` 的前后对比是关键镜头
