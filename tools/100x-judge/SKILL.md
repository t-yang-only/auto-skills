---
name: 100x-judge
description: >-
  Have a second model judge work that is already built: run judge rounds, triage
  every finding with evidence, fix what is real, and check the fixes with a fresh
  judge. Builds nothing new. Use when the user says "judge it",
  "is this ready to ship", "another model should look at this",
  "评审一下 / 换个模型看看 / 能上线吗", or when an existing 100x run needs
  stage 6 without a new build.
license: MIT
x-category: verify
metadata:
  upstream: "DeadInternetStudios/100x-engineer-skill"
  upstream_version: "0.1.2"
  vendored_at: "tools/100x/engineer-skill"
---

# 100x-judge — auto-skills 适配入口

**单一事实源：**

```
../100x/engineer-skill/skills/100x-judge/SKILL.md    ← 67 行，读完再动手
```

## 它解决什么

造东西的模型看不见自己的盲区。换一个模型、只问一句话
**"is this ready to ship, be brutal"**，看它运行中的东西而不是看你的解释。

轮次推进镜头：先代码与行为 → 再 UI/UX → 最后一轮是整体 ship test。
干净的一轮会跳过该镜头的其余轮次。

## 硬约束（上游原文，别自行放宽）

- **只评审，不新建**。要新建请回 `100x` 主技能。
- **每个 finding 必须有裁决**：`accept` / `reject` / `defer`，理由要指向可核对物
  （commit / 文件路径 / 反引号里的命令 / 一个数字）——`100x triage` 会拒绝 `ok`、`blah` 这类空话。
- **`reject` 必须带你自己的证据**（命令输出或截图路径）。"我不同意"不算证据。
- **`defer` 要报出代价**；blocker 级不许 defer。
- **驳回超过一半就要重读**——两个模型共享先验，常见错误是护自己的作品。
- **标题里没有严重度词的 finding 按 blocker 处理**，因此不可 defer。
- 没有第二个模型可起时，明确记 `unreviewed` 并说明，**不许假装评审过**。

## 与 auto-skills 协同

- 评审发现的问题若需要改代码，先 `auto_router.py claim` 拿排他锁再改。
- 收尾：`100x triage` 通过 → `100x finish` → `auto_router.py done`。

## 命令速查

```bash
100x review-call        # 决定这一轮用什么方式起评审，打印轮次与镜头
100x brief              # 开下一轮，归档上一轮，把"上一轮发现 + 你的答复"带给新评审
100x triage             # 检查每个 finding 都有裁决和理由
100x review-verify --requested <model>   # 核对"真的是这个模型在评"，不匹配返回非零
100x run set review '{"status":"reviewed","model":"<model>"}'
```

模型、effort、上下文窗口、超时都在配置里，不在技能里：
`100x config print` 查看，`100x-setup` 修改，`100x doctor` 报告有没有配好评审者。
