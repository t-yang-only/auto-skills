---
name: nm-skills
description: >
  多 Agent 原子任务认领、互斥排他锁与台账协调引擎 (v2.1)。在项目根目录自动建立并维护 agent_word/。
  核心解决：多 Agent 并发同步时抢跑同一任务的竞争冲突 (Race Condition)、同号序号冲突及文件覆盖。
  提供原子任务认领 (claim)、租约排他锁 (Lease with TTL)、文件防撞检查 (check-file)、
  状态看板 (board)、租约续期 (renew) 与完成归档 (done)。
  当用户要求 NM skills、牛马技能、工作登记、Agent 台账、多 Agent 协作排他锁、防重复任务或跨客户端同步时使用。
---

# NM-Skills (牛马多 Agent 协同与排他锁中枢 v2.1)

面向同一个工程目录下的多个 Agent（Codex、Cursor、DeepSeek Harness、Claude Code、WorkBuddy、豆包等），建立**排他性原子任务认领机制**与统一、可回溯的工作台账，**彻底解决多 Agent 在并发同步时同时进行同一个任务、或者产生同号冲突的严重痛点！**

---

## 0. 这个技能怎么跑起来（先读这条）

本目录里 **`scripts/nm_register.py` 是一个转发入口**，真正的实现在同级 auto-skills 仓库的
`scripts/nm_register.py`（原子锁、严格单调编号、租约回收、数据库落库都在那里）。

因此两条路径都能用，**优先用第 1 条**（在主仓库根目录下执行，`--root` 缺省即当前目录）：

```bash
# 方式 1（推荐）：在 auto-skills 仓库根目录
python scripts/nm_register.py board

# 方式 2：在本技能目录
python scripts/nm_register.py board
```

⚠️ 若你的项目不是 auto-skills 仓库本身，`--root` 必须显式指向**被协作的那个工程根目录**，
否则台账会建在 auto-skills 里而不是你的项目里：

```bash
python <auto-skills>/scripts/nm_register.py claim --root "D:\MyProject" \
  --task-id TASK-AUTH-01 --task "重构认证与 JWT 逻辑" --client CODE --files "auth.py,jwt.go"
```

---

## 1. 为什么必须使用 NM-Skills？

在复杂工程或多 Agent 并行环境中，缺乏协调锁会导致灾难：

1. **任务撞车 (Duplicate Work)**：Agent A 与 Agent B 同时看到某个未完成的缺陷或需求，各自开干并提交，导致代码逻辑冲突覆写；
2. **序号冲突 (ID Collision)**：多个 Agent 读取到相同的历史最大编号，并发自增生成相同的编号（如产生多份 015、016）；
3. **僵尸阻塞 (Stale Deadlock)**：某 Agent 认领任务后由于报错或超时崩溃退出，任务永久挂在“进行中”状态无人敢碰。

**NM-Skills 用分布式原子租约锁 (Lease with TTL) 对付这三件事**：认领是原子的（带文件锁），
编号由同一次加锁内分配，租约到期后锁可以被 `gc` 回收。

---

## 2. 目录约定 (`agent_word/`)

以被协作的工程根目录为基准，统一规范为：

```text
<工程根目录>/
`-- agent_word/
    |-- README.md           # 台账与排他协调规范
    |-- 任务认领表.md       # 实时任务排他看板 (TODO / CLAIMED / IN_PROGRESS / DONE)
    |-- 工作登记表.md       # 历史任务流水总表 (严格单调防撞编号)
    |-- 工作日志.md         # 按时间顺序追加的详细工作汇报与复盘
    |-- 技能建议.md         # 汇总本项目已验证的 Skill / MCP / 工具
    |-- API变更.md          # 接口协议变更追溯
    |-- 文件清单.md         # 文件创建与修改追溯
    `-- .locks/             # 原子协调锁与任务租约文件 (系统自动管理)
```

> **运行时状态，不进版本库**：`agent_word/` 记录的是本机各 Agent 的实时认领与工作日志，
> 属本地协作状态而非项目源码。使用本技能的工程应在 `.gitignore` 里加入 `agent_word/`，
> 否则每次认领都会把台账提交进仓库，并与其他机器/他人的状态互相覆盖。

---

## 3. 全部命令（9 条，与实现一一对应）

| 命令 | 作用 | 关键参数 | 非零退出码的含义 |
|---|---|---|---|
| `claim` | 原子认领任务并加排他锁 | `--task`(必填) `--task-id` `--client` `--files` `--ttl` `--force` | 任务已被他人持有 / 文件冲突 → `1` |
| `board` | 重算并打印实时看板 | — | 恒 `0` |
| `check-file` | 只查文件占用，不认领 | `--files`(必填) | 检测到冲突 → `1` |
| `renew` | 为进行中的任务延长租约 | `--task-id`(必填) `--extend`(分钟，默认 30) | 任务不存在或已不属于你 → `1` |
| `done` | 完成任务、释放锁并归档 | `--task-id` `--changes`(必填) `--api` `--files` `--skills` `--mcps` `--tools` | 任务不存在 → `1` |
| `release` | 放弃 / 转交任务 | `--task-id`(必填) `--reason` | 任务不存在 → `1` |
| `gc` | 回收过期僵尸锁 | — | 恒 `0` |
| `whoami` | 查看当前目录的锁状态与活跃任务 | — | 恒 `0` |
| `log` | 查看最近的工作登记流水 | `--limit`(默认 15) | 恒 `0` |

> **退出码是给人以外的东西看的**：Agent 不需要解析中文提示，`1` 就代表「这一步没成，
> 别继续改文件」。这也正是 `claim` 被抢占时要立刻换任务、而不是重试同一任务的原因。

---

## 4. 生命周期（照着做就行）

### 阶段 1：动手前【原子认领任务】(Claim)

**铁律：在修改任何代码、创建任何文件前，必须先执行认领！**

```bash
python scripts/nm_register.py claim --task-id "TASK-AUTH-01" --task "重构系统认证与JWT逻辑" --client CODE --files "auth.py,jwt.go"
```

- 若任务未被认领：获得独占锁，租约默认 **45 分钟**（`--ttl` 可调），自动分配全局唯一单调编号 (如 `NM-CODE-001`)；
- **若任务已被他人进行中**：退出码 `1` 并输出当前持有者、认领时间与剩余租约，**禁止重复进行同一任务**；
- 确有正当理由接管（前任已崩溃、你已确认过）：加 `--force`。

### 阶段 2：实时查看看板 (Board)

```bash
python scripts/nm_register.py board
```

### 阶段 3：长任务【续期】(Renew)

估计要跑超过 45 分钟的任务（大批量重构、全仓扫描、构建+回归），**中途续期**，
不要等锁过期被别人接手：

```bash
python scripts/nm_register.py renew --task-id "TASK-AUTH-01" --extend 30
```

### 阶段 4：任务完成【解除排他锁并归档】(Done)

```bash
python scripts/nm_register.py done \
  --task-id "TASK-AUTH-01" \
  --changes "完成 JWT 鉴权迁移与过期校验" \
  --api "/api/v1/auth/login, /api/v1/auth/refresh" \
  --files "auth.py,jwt.go" \
  --skills "nm-skills,security-best-practices" \
  --tools "edit,pwsh"
```

完成后会自动释放锁、写 `工作登记表.md`、把总结追加到 `工作日志.md`，并把规范落进 `技能建议.md` / `API变更.md` / `文件清单.md`。

### 阶段 5：遇错放弃或释放 (Release)

```bash
python scripts/nm_register.py release --task-id "TASK-AUTH-01" --reason "等待后端接口就绪"
```

> **崩溃了也要有人收尾**：直接崩溃不会自动释放锁，靠下一步的 `gc` 兜底，别手动删 `.locks/` 里的文件。

### 阶段 6：清理超时僵尸锁 (GC)

```bash
python scripts/nm_register.py gc
```

超过租约 TTL 的崩溃会话锁会被回收（TTL 由锁文件 mtime + 45 分钟判定）。

---

## 5. 客户端身份标识规范

| 客户端 | 标识代码 | 示例编号 |
|---|---|---|
| OpenAI Codex | `CODE` | `NM-CODE-001` |
| Cursor | `CUR` | `NM-CUR-002` |
| DeepSeek Harness | `DS` | `NM-DS-001` |
| Claude Code | `CLAUDE` | `NM-CLAUDE-003` |
| WorkBuddy-AI | `WB` | `NM-WB-001` |
| 豆包 / Doubao | `DB` | `NM-DB-002` |

数据库落库时，`client` 字段取环境变量 `NM_CLIENT_ID`（缺省 `CODE`）——
想要落库记录与命令行一致，就把它设成同一个标识。

---

## 6. 配置开关（`auto-skills/.evolution/config.yaml` 的 `nm_skills` 段）

| 键 | 缺省 | 作用 |
|---|---|---|
| `always_enable_project_ledger` | `true` | 任何工程都建 `agent_word/` 台账 |
| `auto_claim_before_edit` | `true` | 改文件前先 claim |
| `auto_check_file_conflicts` | `true` | 动手前先 `check-file` |
| `auto_clean_stale_locks` | `true` | 收尾自动 `gc` |

---

## 7. 什么时候**不要**用

用错场景比不用更贵——它会让你多两次往返，还多一份要维护的台账：

- **单人顺序任务**（一个 Agent、一个任务、没有并发写入风险）：直接做，`claim` 只会增加噪声；
- **纯只读任务**（读代码、查日志、写报告到独立文件）：没有共享写对象，无需排他；
- **任务粒度小于一次文件改动**（改个错别字）：锁的开销大于收益。

判断标准只有一条：**会不会有第二个 Agent 在同一时间改同一批文件？** 会，就必须 claim。
