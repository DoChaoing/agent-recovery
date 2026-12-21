# Agent Recovery

**工具已经写入，Agent 却没记下结果。重启后该不该再执行？**

一个可以直接杀进程的工具调用执行器。用两个独立的 SQLite 文件分别保存 Agent 日志和工单，模拟服务之间无法共用事务的情况。输入是固定的函数调用 JSON，无需模型密钥或网络。

```sh
git clone https://github.com/DoChaoing/agent-recovery.git
cd agent-recovery
python3 demo.py
python3 -m unittest -v
```

macOS / Linux，Python 3.9+，仅标准库。`demo.py` 每轮建立独立临时目录，启动子进程，在指定位置调用 `os._exit`，再由新进程恢复两次。测试会核对仓库中的 [12 组记录](results.json)，另有 8 进程竞争、跨租户、参数冲突和工具输入检查。

## 两个数据库之间的空隙

```mermaid
sequenceDiagram
    participant A as Agent 执行器
    participant J as 本地日志 agent.sqlite
    participant T as 工单服务 tool.sqlite
    A->>J: 保存确认过的操作和参数 prepared
    A->>J: 写入 dispatching
    Note over A,J: 退出 72：工具还未执行
    A->>T: create_ticket(tenant, op, title)
    T->>T: 提交工单和可选的唯一键
    Note over A,T: 退出 73：工具已提交，本地未记账
    T-->>A: 工单号
    A->>J: 保存工单号 done
```

两个故障点都留下 `dispatching`，工具侧分别有 0 和 1 张工单。运行 `demo.py` 后，对照 `tickets_before` 与 `tickets_after`。下表是恢复后的实际工单数：

| 退出点 | 重启时的日志 | keyed：同键重试 | manual：不确定时暂停 | blind：无键重试 |
|---|---|---:|---:|---:|
| 71 · prepared | prepared | 1 | 1 | 1 |
| 72 · dispatching | dispatching | 1 | 0，待核对 | 1 |
| 73 · committed | dispatching | 1 | 1，待核对 | 2 |
| 74 · recorded | done | 1 | 1 | 1 |

`blind` 专门用于演示重复写入。`manual` 进入 `review` 后停止，避免未经确认再次执行；实验没有实现人工对账。`attempts` 包含已写日志但尚未发出的尝试，不能当作远端请求数。

## 手动复现退出 73

```sh
python3 recovery.py start --op order-17 --mode keyed --crash committed
# 此处预期进程以 73 退出，逐条继续执行
python3 recovery.py status --op order-17
python3 recovery.py resume --op order-17
python3 recovery.py resume --op order-17
```

默认写入 `.state/`。第一次恢复后得到 `done` 和原工单号，再次恢复直接读取日志。重复实验请用新的 `--op` 或新的 `--store` 目录。可选 `--tenant` 和 `--call tool-call.json`。起始请求的 `--mode` 和参数会持久化，恢复时不能更换。

## 接到 Agent 的工具调用

```python
import json
from pathlib import Path
from recovery import run

call = json.loads(Path("tool-call.json").read_text())
# 租户来自登录会话，操作 ID 来自应用持久化的用户确认。
result = run(".state", "team-a", "op-42", call=call)
print(result["state"], result["ticket"])
```

`parse_call` 只接收 `create_ticket` 和一个 `title` 参数。模型重新规划时可以改变调用 ID，同一笔用户确认仍然沿用原操作 ID。应用应先验证授权、保存确认，再调用执行器。

## 适用边界

- `keyed` 依赖工单库的 `UNIQUE(tenant, op)` 和事务。键必须保留到最后一次可能的重放；多种工具共享存储时还要区分工具名。
- 两份存储位于同一主机，`flock` 串行化同一目录的本地执行器。没有测试跨主机锁、机器断电、数据损坏或生产吞吐量。
- 实验模拟模型输出，实际执行 SQLite 事务和进程退出。工具若不提供幂等或可信查单能力，单靠本地日志无法解决两个故障点的歧义。

[阅读实验分析](https://dochaoing.github.io/lab/agent-recovery/) · [更多实验：工具重试与 Pulsar 消息重投](https://github.com/DoChaoing/chao-lab)
