# auto-skills 50 大核心成员能力映射矩阵 (Capability Map v2.6)

> auto-skills 采用母 Skill 架构，内部 `tools/` 完整收拢 50 个顶尖高星通用成员技能。
> 具备 6 级多根自适应寻址机制，兼顾本地独立自洽与系统级跨环境调用。
> 本表的权威数据源是 `tools/registry.json`（由 `scripts/tool_onboarder.py --scan` 生成）。

---

## 1. 50 大成员能力全景矩阵

| 序号 | 成员 Skill | 生命周期阶段 | 核心定位与职责 |
|---|---|---|---|
| 01 | `using-superpowers` | `general` | **全局基准**：每次动作前强制全盘扫描可用技能，输出声明 |
| 02 | `skills-manager-cli` | `implement` | 驱动 `skm` 工具，完成全平台软链接纳管、跨端同步与修复 |
| 03 | `codex-memory-guard` | `handoff` | 跨轮任务边界防护、关键记忆写入与上下文压缩守卫 |
| 04 | `nm-skills` | `handoff` | 多 Agent 原子任务排他认领、防同号冲突与工作台账 (v2.0) |
| 05 | `find-skills` | `acquire` | 「有没有技能做 X」：调用 npx skills 快速安装社区技能 |
| 06 | `skill-discovery` | `acquire` | 社区技能多维对比、选型评估与质量审查 |
| 07 | `skillnet` | `acquire` | 技能供应链：将现有代码/文档/日志/轨迹逆向沉淀为标准技能 |
| 08 | `codebase-onboarding` | `understand` | 陌生仓库系统侦察，输出架构映射、入口目录与上手指南 |
| 09 | `grill-me` | `design` | 方案质询、压力测试、反例深挖，极限暴露需求漏洞 |
| 10 | `brainstorming` | `design` | **硬门禁**：意图与设计深度对话，未获用户批准严禁编码 |
| 11 | `markdown-viewer` | `design` | 架构可视化：Mermaid 流程图/时序图、Vega 交互图表生成与渲染 |
| 12 | `test-driven-development` | `verify` | TDD 红绿重构铁律：先写失败测试用例，再写业务实现 |
| 13 | `ponytail` | `implement` | 极简代码哲学：YAGNI、标准库优先、严控新依赖与代码冗余 |
| 14 | `cli-creator` | `implement` | 将 API、本地脚本或后台服务封装为标准工业级 CLI 命令行工具 |
| 15 | `jupyter-notebook` | `implement` | 交互式数据科学、算法原型探索与 Jupyter (.ipynb) 脚手架 |
| 16 | `systematic-debugging` | `verify` | 4 步系统性根因诊断环：确定性复现 -> 逆向溯源 -> 单点微创修复 -> 防退化 |
| 17 | `code-review` | `verify` | 5 轴代码严审：逻辑正确性、安全防御、架构开闭、复杂度与可测性 |
| 18 | `verification-before-completion` | `verify` | **证据先于断言**：未跑新鲜验证命令不得声称完成（吸收 obra/superpowers） |
| 19 | `receiving-code-review` | `verify` | 逐条回应 review 意见：分类处理、不辩解、不同意要说理并附证据 |
| 20 | `diagnosing-skills` | `verify` | 会话/技能故障诊断：查轨迹表定位断点，行级证据 + 脱敏导出 |
| 21 | `security-best-practices` | `verify` | 语言与框架特定安全漏洞审计（XSS/注入/密钥泄露）与加固 |
| 22 | `authorized-pentest-guard` | `verify` | 合法授权渗透、漏洞 PoC 验证与防误拒技术守卫 |
| 23 | `playwright` | `verify` | 真实无头浏览器端到端自动化测试、表单录制、截图走查与数据采集 |
| 24 | `gh-fix-ci` | `verify` | GitHub Actions CI/CD 流水线报错诊断、日志审查与自愈修复 |
| 25 | `codex-project-closeout` | `handoff` | 工程交付收尾归档、交付物核验与知识库落盘 |
| 26 | `team-handoff` | `handoff` | 多 Agent 任务移交协议、状态断点保存与复盘检查点 |
| 27 | `memory-consolidate` | `handoff` | 长期记忆梳理、合并去重、冲突裁决与项目事实归档 |
| 28 | `talk-like-girlfriend` | `persona` | 显式口令 `/gf` 激活亲昵女友人格层（与底层代码逻辑严格解耦） |
| 29 | `caveman` | `persona` | 显式口令 `/caveman` 激活洞穴人极限压缩模式（降低 65% token） |
| 30 | `no-negative-echo` | `persona` | 消除此地无银三百两式的纠错痕迹与多余解释，保持干净交付 |
| 31 | `incremental-implementation` | `implement` | **增量实现**：薄垂直切片（改一点/验一点/提交一点），禁止大爆炸式改动 |
| 32 | `using-git-worktrees` | `implement` | **物理隔离**：并行 Agent 各用一个 worktree，与 nm-skills 认领锁互补 |
| 33 | `requesting-code-review` | `verify` | **请人审查**：交可验证上下文与自审结果，与 receiving-code-review 成对 |
| 34 | `writing-plans` | `design` | **写计划**：把已定方向拆成可验证、可提交的步骤，减少执行时的决策 |
| 35 | `finishing-a-development-branch` | `handoff` | **分支收尾**：合并前清单、合并形状选择、清理 worktree 与认领，放弃时留记录 |
| 36 | `resolving-merge-conflicts` | `verify` | **解冲突**：追第一手来源定意图，能并存就并存，绝不 --abort |
| 37 | `writing-for-agents` | `design` | **元技能**：指针措辞决定触发，禁止是失败模式，引领词锚定执行 |
| 38 | `research` | `understand` | **调研**：一手来源回溯，查无果的路径也记下来 |
| 39 | `domain-modeling` | `design` | **领域**：术语表 + ADR 三条件，就地更新不攒批 |
| 40 | `git-guardrails` | `verify` | **防护**：拦破坏性 git 命令，必须同时验证拦截与放行 |
| 41 | `wizard` | `implement` | **向导**：生成人工步骤脚本，值必须有来源与落点 |
| 42 | `retro` | `verify` | **复盘**：从会话倒推环境改进点；机械性违规建检查，判断题才写标准 |
| 43 | `investigation-first` | `understand` | **调查**：先出「事实/推断/未知」三栏再下判断；走马观花不算调查，调查有预算 |
| 44 | `contradiction-analysis` | `understand` | **矛盾**：主要矛盾只能有一个；因果/根源/阶段三检验判定，并列监控转化风险 |
| 45 | `100x` | `implement` | **原型流水线**：一句话→经形式验证(verify/ledger.tsv)、截图取证与第二模型评审的原型；`100x finish` 拒绝无证据的完成声明 |
| 46 | `100x-judge` | `verify` | **第二模型评审**：换一个模型只问「能上线吗，别客气」，逐条 triage（accept/reject/defer 均须带可核对证据） |
| 47 | `100x-solo` | `implement` | **单模型全流程**：禁子代理与第二模型，以成文自我挑战代替评审，报告必须声明「没有第二个模型看过」 |
| 48 | `executing-plans` | `implement` | **计划执行**：本会话按顺序实施，适用于选了内联执行或无子代理工具 |
| 49 | `dispatching-parallel-agents` | `implement` | **并行分派**：2+ 互不依赖、无共享状态的任务并行分给多个代理 |
| 50 | `subagent-driven-development` | `implement` | **子代理开发**：子代理承接计划里的独立任务，逐项验收 |

---

## 2. 编排流水线与阶段流转规则

Pre-flight -> Manage -> Acquire -> Understand -> Clarify -> Design (Gate) -> Implement (TDD/YAGNI) -> Verify (Debug/Review/Security) -> Handoff (Closeout)

1. **绝对前置**：`using-superpowers` 永远作为执行序列的第 0 步，不可跳过。
2. **硬性门禁**：在创造性或重构任务中，`brainstorming` 拥有绝对否决权——未获用户明确批准，绝不开启实施阶段。
3. **实施准则**：优先执行 `test-driven-development` 确认失败测试，再交由 `ponytail` 以最小充分方式通过测试；跨多文件的改动按 `incremental-implementation` 切成薄垂直切片，并行作业时按 `using-git-worktrees` 隔离工作树。
4. **质量防线**：任何代码提交前，先经由 `systematic-debugging` 排除潜在隐患，再通过 `code-review` 与 `security-best-practices` 完成安全与质量闭环。
5. **完成纪律**：声称任何「完成 / 修好 / 通过」之前，必须走 `verification-before-completion` 的验证闸门（跑命令、读输出、留证据）。
6. **反馈纪律**：收到审查意见时按 `receiving-code-review` 逐条分类回应；会话异常时用 `diagnosing-skills` 查轨迹表定位断点。
7. **人格解耦**：`talk-like-girlfriend` / `caveman` 仅覆盖自然语言表达层，代码实现与技术判断严格执行底层工程纪律。

