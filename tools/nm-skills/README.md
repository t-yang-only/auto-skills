# NM-Skills 🐂🐎 (牛马多 Agent 协同与排他锁中枢)
> **Atomic Task Claiming, Mutual Exclusion Lease & Distributed Work Ledger Engine (v2.1)**  
> 专为解决多 Agent 并发同步时「抢跑同一任务」、「同号序号冲突」与「文件冲突覆写」而生的排他性协同中枢。

[![Python 3.8+](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Agent Skills Ready](https://img.shields.io/badge/Agent%20Skills-Standard-green.svg)](https://agentskills.io/)
[![Zero Race Conditions](https://img.shields.io/badge/Concurrency-Atomic%20Lease%20Lock-brightgreen.svg)]()

---

## 🌟 核心痛点与解决方案 (Why NM-Skills?)

在同一个项目目录下，当多个 AI 编程代理（Codex、Cursor、DeepSeek Harness、Claude Code、WorkBuddy、豆包）协同作业时，极易陷入混乱：

1. **任务撞车 (Race Condition)**：两个 Agent 同时发现同一个缺陷，分别开工修改，提交时造成冲突覆盖；
2. **同号序号冲突**：缺乏原子分配器，两个 Agent 同时读取最大编号，双双分配出 `015` 或 `016`；
3. **僵尸阻塞**：某 Agent 崩溃退出，任务永久挂在“进行中”状态。

**NM-Skills 用分布式原子租约排他锁 (Lease with TTL) 兜住这三件事！**

---

## 🚀 怎么跑（先看这一条）

本目录的 `scripts/nm_register.py` 是**转发入口**，真正实现在同级 auto-skills 仓库的
`scripts/nm_register.py`。两条路径都能用：

```bash
# 方式 1（推荐）：在 auto-skills 仓库根目录
python scripts/nm_register.py board

# 方式 2：在本技能目录
python scripts/nm_register.py board

# 协作的是别的工程时，务必显式指定 --root，否则台账会建在 auto-skills 里
python <auto-skills>/scripts/nm_register.py claim --root "D:\MyProject" \
  --task-id TASK-AUTH-01 --task "重构认证模块" --client CODE --files "auth.py"
```

---

## 🏗️ 目录规范 (`agent_word/`)

在项目根目录下自动建立并维护 `agent_word/`：

```text
agent_word/
├── README.md           # 台账与排他协调说明
├── 任务认领表.md       # 实时排他认领看板 (TODO -> CLAIMED -> IN_PROGRESS -> DONE)
├── 工作登记表.md       # 历史任务流水总表 (严格单调递增编号)
├── 工作日志.md         # 按时间追加的详细工作汇报与复盘
├── 技能建议.md         # 推荐 Skill / MCP / 工具沉淀
├── API变更.md          # 接口协议变更追溯
├── 文件清单.md         # 文件创建与修改清单
└── .locks/             # 原子排他锁与租约文件 (系统自动管理)
```

> `agent_word/` 是**运行时状态**，使用本技能的工程应把它加进 `.gitignore`。

---

## 🧾 九条命令一览

| 命令 | 作用 | 关键参数 | 退出码 1 的含义 |
|---|---|---|---|
| `claim` | 原子认领并加排他锁 | `--task` `--task-id` `--client` `--files` `--ttl` `--force` | 已被他人持有 / 文件冲突 |
| `board` | 打印实时看板 | — | 不返回 1 |
| `check-file` | 只查占用，不认领 | `--files` | 检测到冲突 |
| `renew` | 延长租约 | `--task-id` `--extend` | 任务不存在或不属于你 |
| `done` | 完成、释放并归档 | `--task-id` `--changes` `--api` `--files` `--skills` | 任务不存在 |
| `release` | 放弃 / 转交 | `--task-id` `--reason` | 任务不存在 |
| `gc` | 回收过期僵尸锁 | — | 不返回 1 |
| `whoami` | 当前目录的锁状态 | — | 不返回 1 |
| `log` | 最近工作流水 | `--limit` | 不返回 1 |

**退出码比中文提示更适合被程序消费**：`1` = 这一步没成，别接着改文件；`claim` 被抢占时应该换任务，而不是重试同一个 `task-id`。

---

## 🔁 标准生命周期

```bash
# 1. 动手前认领（默认租约 45 分钟，自动分配 NM-CODE-001 这类编号）
python scripts/nm_register.py claim --task-id "TASK-AUTH-01" \
  --task "重构系统认证模块" --client CODE --files "auth.py"

# 2. 随时看板
python scripts/nm_register.py board

# 3. 长任务中途续期（别等锁过期被别人接手）
python scripts/nm_register.py renew --task-id "TASK-AUTH-01" --extend 30

# 4. 完成后归档（释放锁 + 写登记表 + 追加工作日志）
python scripts/nm_register.py done --task-id "TASK-AUTH-01" \
  --changes "完成 JWT 鉴权迁移与过期校验" --files "auth.py" --skills "nm-skills"

# 5. 中途放弃
python scripts/nm_register.py release --task-id "TASK-AUTH-01" --reason "前置接口未就绪"

# 6. 崩溃后的兜底：回收过期锁（直接崩溃不会自动解锁）
python scripts/nm_register.py gc
```

---

## ⚙️ 配置开关

`auto-skills/.evolution/config.yaml` 的 `nm_skills` 段：

| 键 | 缺省 | 作用 |
|---|---|---|
| `always_enable_project_ledger` | `true` | 任何工程都建 `agent_word/` |
| `auto_claim_before_edit` | `true` | 改文件前先 claim |
| `auto_check_file_conflicts` | `true` | 动手前先 `check-file` |
| `auto_clean_stale_locks` | `true` | 收尾自动 `gc` |

---

## 🚫 什么时候不要用

判断标准只有一条：**会不会有第二个 Agent 在同一时间改同一批文件？**

不会就别用——单人顺序任务、纯只读任务（读代码 / 查日志 / 写独立报告）、
小于一次文件改动的任务（改个错别字），加锁只会增加噪声与两次往返。

---

## 📜 许可证 (License)

本项目基于 [MIT License](LICENSE) 开源发布。
