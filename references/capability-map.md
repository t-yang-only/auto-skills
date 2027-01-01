# 成员与适用场景

路由表声明 52 个成员，随仓提供 50 个工具目录。`scripts/skill_catalog.py` 维护路由名称。`tools/registry.json` 维护仓库内各工具的分类和触发条件。最后两项是可选的外部入口。使用前运行 `python scripts/auto_router.py --list` 核对本机状态。

## 怎么选

用户指定技能时，先定位它的 `SKILL.md`。用户只描述任务时，从下表挑与当前阶段最相关的成员。先查原因再修改，验证实际结果再交接。下表按成员编号排列，编号不决定调用顺序。

| 序号 | 成员 | 分类 | 何时使用 |
| --- | --- | --- | --- |
| 01 | `using-superpowers` | `general` | 判断当前任务需要哪些技能与流程 |
| 02 | `skills-manager-cli` | `implement` | 用本机技能管理器检查安装、链接和同步 |
| 03 | `codex-memory-guard` | `handoff` | 长任务换轮次前保留目标、进度与未决问题 |
| 04 | `nm-skills` | `coordination` | 认领任务、续约、核对文件范围并登记交接 |
| 05 | `find-skills` | `acquire` | 按需求查找现有的社区技能 |
| 06 | `skill-discovery` | `acquire` | 比较技能候选的适用范围、依赖和维护成本 |
| 07 | `skillnet` | `acquire` | 把可以复用的经验整理成技能，核验来源 |
| 08 | `codebase-onboarding` | `understand` | 定位陌生仓库的入口、模块、依赖与测试 |
| 09 | `grill-me` | `design` | 通过有针对性的问题澄清需求约束 |
| 10 | `brainstorming` | `design` | 改动前探索方案并确定验收标准 |
| 11 | `markdown-viewer` | `design` | 预览 Markdown 排版 |
| 12 | `test-driven-development` | `verify` | 为行为变更先写可复现的失败用例 |
| 13 | `ponytail` | `implement` | 精简实现，减少当前需求用不到的代码 |
| 14 | `cli-creator` | `implement` | 设计命令行参数、帮助文本、输出和退出码 |
| 15 | `jupyter-notebook` | `implement` | 创建或整理可复现实验笔记本 |
| 16 | `systematic-debugging` | `verify` | 复现故障、验证原因并检查修复 |
| 17 | `code-review` | `verify` | 检查变更中的正确性、兼容性与测试缺口 |
| 18 | `verification-before-completion` | `verify` | 交付前复跑检查并保留结果 |
| 19 | `receiving-code-review` | `implement` | 核对评审意见并处理成立的问题 |
| 20 | `diagnosing-skills` | `verify` | 排查技能触发、说明文件和依赖问题 |
| 21 | `security-best-practices` | `verify` | 审查默认设置、权限和敏感信息处理 |
| 22 | `authorized-pentest-guard` | `verify` | 核实安全工作的授权范围与限制 |
| 23 | `playwright` | `verify` | 在浏览器中验证页面与用户路径 |
| 24 | `gh-fix-ci` | `verify` | 定位 GitHub Actions 检查失败的原因 |
| 25 | `codex-project-closeout` | `handoff` | 汇总完成项、验证结果和项目交付物 |
| 26 | `team-handoff` | `handoff` | 写清交接进度、阻塞项与接手步骤 |
| 27 | `memory-consolidate` | `handoff` | 合并经确认的长期信息并清理重复条目 |
| 28 | `talk-like-girlfriend` | `persona` | 按用户明确选择调整表达风格 |
| 29 | `caveman` | `persona` | 按需使用精简表达 |
| 30 | `no-negative-echo` | `persona` | 避免重复用户的负面措辞 |
| 31 | `incremental-implementation` | `implement` | 把改动拆成可独立验证的小步骤 |
| 32 | `using-git-worktrees` | `implement` | 为并行开发隔离 Git 工作目录 |
| 33 | `requesting-code-review` | `verify` | 准备评审所需的范围、上下文和验收条件 |
| 34 | `writing-plans` | `design` | 把已确认的方案拆成有依赖关系的执行步骤 |
| 35 | `finishing-a-development-branch` | `handoff` | 验证开发分支并按授权集成或清理 |
| 36 | `resolving-merge-conflicts` | `verify` | 核对冲突双方的意图，解决后复跑测试 |
| 37 | `writing-for-agents` | `design` | 编写供其他智能体执行的任务说明 |
| 38 | `research` | `understand` | 按问题查证来源、核对证据并说明不确定性 |
| 39 | `domain-modeling` | `design` | 澄清领域术语、边界与业务规则 |
| 40 | `git-guardrails` | `verify` | 检查 Git 操作可能影响的分支与本地改动 |
| 41 | `wizard` | `implement` | 引导配置与工具初次使用 |
| 42 | `retro` | `verify` | 复盘结果并提取可复用的改进项 |
| 43 | `investigation-first` | `understand` | 验证现状、复现条件和影响范围 |
| 44 | `contradiction-analysis` | `understand` | 对照互相冲突的观察与前提 |
| 45 | `100x` | `implement` | 需要独立运行包的原型开发入口 |
| 46 | `100x-judge` | `verify` | 需要独立运行包的评审入口 |
| 47 | `100x-solo` | `implement` | 需要独立运行包的单人执行入口 |
| 48 | `executing-plans` | `implement` | 按已确认计划逐步执行并检查结果 |
| 49 | `dispatching-parallel-agents` | `implement` | 在允许并行的独立任务间分配工作 |
| 50 | `subagent-driven-development` | `implement` | 按独立任务委派实现并核对交付结果 |
| 51 | `hacker-skills` | `security` | 可选的外部安全工程入口 |
| 52 | `ppt-skill` | `presentation` | 可选的演示文稿制作与排版入口 |

## 常见组合

- **修复回归**。用 `systematic-debugging` 定位触发条件，保存失败用例，修复后用 `verification-before-completion` 核对结果。
- **跨模块改动**。先用 `codebase-onboarding` 确认模块和入口，再用 `writing-plans` 拆出可独立验证的步骤。多人并行时按文件范围认领任务。
- **接手未完成的工作**。用 `nm-skills` 查看占用范围，用 `team-handoff` 核对已验证的内容、剩余风险和复现命令。
- **评估组件是否可用**。能找到 `SKILL.md` 只表示存在说明。仍需按成员说明核对运行包、客户端和项目权限。`100x` 系列共用单独的运行包，仓库中的适配入口可以独立存在。

## 更新清单

增删成员后，检查路由声明、目录、`SKILL.md` 元数据、台账和本表中的名称与分类。`python scripts/sync_skill_counts.py --check` 只核对文字中的数字。确认锚点唯一后可去掉 `--check` 执行修正。运行 `python scripts/run_checks.py --suite registry --suite doc_tree_guards --suite member_contract` 复核实际目录、负向用例和成员契约。
