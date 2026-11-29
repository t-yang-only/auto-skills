---
name: 100x-solo
description: >-
  Run the whole 100x pipeline inside this one chat with no subagents, no helpers
  and no second model: it judges its own work in writing, from another chair, at
  every step, and the report and final message say that nobody else looked. Use
  when the user says "solo", "do it all yourself", "never delegate",
  "不要子代理 / 全都你自己做 / 别开子任务", or when the environment forbids
  launching a second model.
license: MIT
x-category: implement
metadata:
  upstream: "DeadInternetStudios/100x-engineer-skill"
  upstream_version: "0.1.2"
  vendored_at: "tools/100x/engineer-skill"
---

# 100x-solo — auto-skills 适配入口

**单一事实源：**

```
../100x/engineer-skill/skills/100x-solo/SKILL.md    ← 61 行，读完再动手
```

## 它改了什么

同样的 8 阶段流水线，但**任何地方本该起评审的步骤，改成一次成文的自我挑战**：

> Let's analyze this. Is it correct? Is it good? Be brutal.
> Assume it is not, and find out why.

主语是"运行中的东西和磁盘上的文件"，不是"我当初怎么想的"。

## 硬约束（上游原文）

- **绝不启第二个模型**，任何理由都不行。`100x helper` / `100x review-run` /
  `100x night` / `claude -p` / `codex exec` / 浏览器子代理全都不许。
  用工具可以，把活交给别的模型不行。
- **挑战文件就是证据**。没留下文件的一次审视等于没发生过。
- **先写怀疑再跑，先写发现再改**。事后补一份来通过检查的挑战，价值为零。
- **不许写"另一个模型看过"**，不许点名没跑过的评审，不许用措辞暗示。
- **`no verification` 不适用**：属性账本照样要建，每条属性照样要先证明能失败。
- **`max N subagents` 被丢弃**，首行要说明。
- **`100x-grind` 不适用**：它需要一个真评审说 yes，本模型不能兼任。

## 与 auto-skills 协同

- 本模式天然贴合"本机无子代理权限"或"用户明确禁止委派"的场景。
- 收尾顺序不变：`100x solo check` → `100x finish` → `auto_router.py done`。
- 最终消息要多一行：
  **"Solo run: no other model looked at this. The judging was this model checking itself."**

## 命令速查

```bash
100x run set mode solo    # 必须在 100x init 之后立刻执行
100x solo new plan        # 或 core / build / depth / properties，按阶段
100x solo check           # 每个挑战文件都要过
100x ref solo             # 自我挑战的完整规程
```
