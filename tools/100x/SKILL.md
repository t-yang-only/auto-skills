---
name: 100x
description: "Turn one brief into a prototype that is finished, reviewed by a second model, and proven with screenshots plus a formal-verification ledger. Use when the user says \"100x\", asks for a prototype worth keeping, wants \"almost works\" turned into \"actually ships\", wants property-level verification (state, transitions, pre/post-conditions, invariants, liveness), or wants the one thing that must not break tested hard before delivery. Number phrases set the run: \"3 versions\", \"for 10 hours\", \"5 rounds of judging\", \"max 5 subagents\". Not for a one-line edit or a question: those get a direct answer. 触发场景：用户说 100x、要\"值得留下的原型\"、要把\"几乎能用\"做成\"真能用\"、 要求属性级形式验证、要求交付前有第二模型评审与截图证据账本时。"
license: MIT
x-category: implement
x-version: "0.1.2"
metadata:
  upstream: "DeadInternetStudios/100x-engineer-skill"
  upstream_version: "0.1.2"
  vendored_at: "tools/100x/engineer-skill"
  suite: "100x 100x-judge 100x-solo 100x-mockup 100x-wrapup 100x-overnight 100x-report 100x-setup 100x-continue 100x-grind 100x-status 100x-adhd 100x-bakeoff"
---

# 100x — auto-skills 适配入口

**上游技能的单一事实源是 vendored 上游包（默认不随本仓库分发）：**

先按 `engineer-skill/UPSTREAM.md` 把上游拉取到本目录，然后读：

```
engineer-skill/skills/100x/SKILL.md      ← 先完整读它，再动手
engineer-skill/skills/100x/references/   ← 进入某阶段时才读对应 reference
```

本文件**不复制**上游流程细节（复制必然漂移），只补三件上游不知道的事：
auto-skills 环境下的 CLI 起法、与 nm-skills 台账的协同、以及已验证的边界。

## 1. CLI 起法

`100x` 命令已装在 PATH（`~/.local/bin/100x.cmd` → `node <vendored>/bin/100x.mjs`）。

```bash
100x --version        # 期望 0.1.2 或更新
100x doctor           # 检查安装；说缺什么就按它说的补
100x help <command>   # 每个命令的参数
```

`100x` 不在 PATH 时，用显式路径等价调用：

```bash
node "<本技能目录>/engineer-skill/bin/100x.mjs" <command> [args]
```

要求：Node ≥ 22、git 可用。
浏览器检查用 Playwright，`100x browsers` 会自己装。

## 2. 与 auto-skills 协同

**两套门禁叠加，不是二选一：**

| 动作 | 命令 |
|---|---|
| 动手前认领（nm-skills 排他锁） | `python scripts/auto_router.py claim --task-id <ID> --task <NAME> --files <FILES>` |
| 跑 100x 流水线 | 按上游 `skills/100x/SKILL.md` 的 Stage 0→8 |
| 收尾验证据 | `100x finish`（它会自己算，不听笔记） |
| 交还台账 | `python scripts/auto_router.py done --task-id <ID> --changes <CHANGES> --files <FILES>` |

`100x finish` 通过 ≠ 可以收工：还要 `auto_router.py done` 释放锁。
反过来，`auto_router.py done` 也不能替代 `100x finish` 的证据要求。

## 3. `100x finish` 拒绝什么（这就是"完成"的定义）

它**自己算**而不是信汇报，会拒绝：

- hero 不是项目内真实、非空白的 PNG 截图
- 截图矩阵早于本次运行开始，或不是 `100x shots` 签名的
- `ship` 还带着未处理的 broken 级问题
- must-not-break 检查背后没有输出（`screen-sizes` 类需要它签名的全分辨率轮转）
- 打磨轮次不在磁盘上，或打磨轮没有对应的评审
- 被抛光过的 mockup（mockup 结束态必须是 UNREVIEWED）
- `project.md` 有未写的段落
- 已关闭的 ask 没有证据
- 有未 triage 的 finding
- 某条属性 stale / broken / 从未失败过（**每条属性必须先证明它在植入 bug 时变红，才算数**）
- pitch 或 verdict 的理由长到在手机上读不完

翻成一句话：**没有截图、没有第二模型评审、没有"能失败"的证明，就不算完成。**

## 4. 什么时候不用它

- 单行改动、改文案、查状态、回答问题 → 直接做，并走 `--mode fast`
- 只需要"看看长什么样"、15 分钟出个能动的壳 → 用 `100x-mockup`（它会明说 UNREVIEWED）
- 只是要第二个模型评审已有成果、不再新建 → 用 `100x-judge`
- 不允许任何子代理/第二个模型 → 用 `100x-solo`

## 5. 编号短语（只有这些会改变运行）

| 写 | 效果 |
|---|---|
| `3 versions` | 做 3 版，只把最好的做完 |
| `for 10 hours` / `until 6am` | 用满该时长；时间没到 `100x finish` 会拒绝 |
| `5 rounds of judging` | 评审轮数 |
| `max 5 subagents` | 同时最多几个帮手（默认 1） |
| `no verification` | 关掉属性验证（默认开） |

"fast"、"quick"、"prototype"、"mvp" **不改变任何东西**，照常完整构建。
启动时那行 pre-flight 必须报出你读到了哪些短语——用户靠这一行抓误读。

## 6. 已验证 / 未验证的边界

- 已验证：`?version` 0.1.2、`help` 全部命令可列、`doctor` 可跑、vendored 副本从 `tools/` 下可直接起。
- 未验证：完整一轮 8 阶段真实跑完（耗时长且要真实项目）、Playwright 浏览器检查、`finish` 的拒绝分支。

首次真要跑之前，先 `100x doctor` 并读一遍 `100x-setup`（它要问"哪个模型干哪份活"）。

## 7. 许可与出处

上游 MIT，作者 DeadInternetStudios。版权与来源声明见
`engineer-skill/NOTICE.md` 与 `UPSTREAM.md`。本仓库只做适配，不改上游代码；
升级方式见 `engineer-skill/UPSTREAM.md`（或重新拉取上游 release 覆盖 vendored 目录）。
