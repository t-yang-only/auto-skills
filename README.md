# auto-skills ⚡🤖
> **Next-Gen AI Development Workflow Orchestrator, Multi-Skill Router & Multi-Agent Coordination Hub (v3.0 Flagship)**  
> 全能旗舰级 AI 研发与多 Agent 协同总控中枢：深度融合多 Agent 牛马协同台账 (nm-skills v2.0)，自洽收拢 50 大顶流核心技能，提供排他防撞、自适应多根寻址与 SDLC 阶段感知流水线。

[![Python 3.8+](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Agent Skills Ready](https://img.shields.io/badge/Agent%20Skills-Standard-green.svg)](https://agentskills.io/)
[![Zero Missing Members](https://img.shields.io/badge/Members-50%20Self--Contained-brightgreen.svg)]()
[![Multi-Agent Mutual Exclusion](https://img.shields.io/badge/Coordination-Atomic%20Lease%20Lock-brightgreen.svg)]()
[![Full SDLC Pipeline](https://img.shields.io/badge/SDLC-Preflight%E2%86%92Design%E2%86%92TDD%E2%86%92Review%E2%86%92Closeout-blue.svg)]()

---

## 🌟 为什么选择 auto-skills v3.0？ (Why auto-skills?)

当开发环境安装了数十个甚至上百个 Agent Skills，且多个 AI 编程代理（Codex、Cursor、DSH、Claude、WorkBuddy、豆包）在同一工程下协作时，开发者和 AI 往往面临严重混乱：
1. **任务撞车与重复施工**：多个 Agent 同时发现同一个缺陷，各自开工修改，提交时造成严重代码冲突与覆盖。
2. **序号冲突与日志错乱**：缺乏全局互斥机制，多个 Agent 同时读取历史流水，分配出相同的编号（如同号 015、016 冲突）。
3. **盲目动手写代码**：跳过需求澄清、方案设计与测试，直接在主分支敲代码，导致反复推倒重来。
4. **跨轮遗忘与交接断层**：复杂任务多轮对话后状态丢失，缺乏客观的工程台账与交接标准。

**auto-skills v3.0** 专为解决全流程治理与多 Agent 协同而生：
- **深度融合 nm-skills 牛马协同台账**：原生搭载分布式原子任务认领 (`claim`)、租约排他锁 (`Lease with TTL`)、严格单调递增编号分配器与实时看板 (`board`)，彻底根除任务冲突；
- **自洽收拢 50 个高星通用技能**：你只需输入任务意图，调度引擎将自动为你生成端到端的执行流水线，并严格保证各阶段的硬门禁！

---

## 🏗️ 架构与 50 大内置成员 (Architecture & Tools)

auto-skills 内部收拢所有成员，100% 自洽且支持多根自适应寻址：

```text
auto-skills/
├── SKILL.md                # 技能主入口规范、多 Agent 协同规则与生命周期契约
├── README.md               # 项目主说明文档
├── aoci.txt                # AOCI-CODE 认知根声明 (CognitionSet 注册与卷拓扑)
├── aoci.meta.txt           # AOCI-CODE 元数据卷 (标签字典与 FRAS 规范约束)
├── aoci.code.txt           # AOCI-CODE 代码认知卷 (FRAS 仓库认知地图)
├── LICENSE                 # MIT 开源协议
├── .gitignore              # Git 忽略配置 (包含 .evolution 私有进化区保护)
├── .gitattributes          # 统一行尾为 LF (防 Windows autocrlf 把检出改成 CRLF)
├── requirements.txt      # Python 运行时依赖 (PyYAML / pymysql / cryptography)
├── config/                 # 统一配置目录 (首次下载所有细节字段全为空)
│   ├── config.yaml         # 默认空白配置文件模板
│   ├── config.example.yaml # 完整配置说明与注释范本
│   └── db.password.example # 数据库密码文件范本 (复制为 db.password 并填真值)
├── scripts/
│   ├── auto_router.py      # v3.0 智能多根自适应寻址、任务分级与协同命令分发器
│   ├── db_sync.py          # 数据库存储与全链路自动落库引擎 (MySQL 8.4 专有子账户支持)
│   ├── experience_mining.py# 历史工具链调用与经验挖掘沉淀引擎 (30天滚动清理)
│   ├── config_manager.py   # 全局配置管理与双轨自适应合并引擎
│   ├── wizard_setup.py     # 首次调用配置向导与跨 Agent 自动连接集成器
│   ├── pull_persona_traits.py # 从知识库自适应拉取女友人格定义与温情特性
│   ├── nm_register.py      # 原生内置：多 Agent 原子任务认领、排他租约锁与台账维护
│   ├── sync_evolution.py   # 用户个人私有 Git 仓库自动同步与推送引擎（--pull 拉取 / 默认推送）
│   ├── op_journal.py       # 操作日志：私有库拉取、技能下载、上传私有库、记忆四类动作的追加记录与查询
│   ├── skill_usage.py      # 内部子技能调用统计：每次路由派发了哪几个成员、各被派发多少次（--days/--json/--top），落 .evolution/stats/；每记一次即自动推送私有库（sync_evolution.auto_sync_private_evolution，后台执行不阻塞调用）
│   ├── agent_memory.py     # 跨 agent 私有记忆层：五轨（user/memory/key/project/daily）读写 + 分层注入 + 分支过滤 + 归档/删除 + 导入导出
│   ├── project_registry.py # 跨 Agent 项目登记库：每次调用自动登记（模糊名/核心要点/阶段/机器指纹/推送回执），换 Agent 或换机器可接手
│   ├── notify_push.py      # 多渠道消息同步中心 (支持 8 大主流推送渠道)
│   ├── git_push_notify.py  # 自动化 Git 提交、推送与多渠道广播联动
│   ├── obsidian_bridge.py  # Obsidian 本地/在线双模知识库自适应同步桥梁
│   ├── init_evolution_vault.py # 个人私有双轨进化仓库初始化向导
│   ├── tool_onboarder.py   # 新技能自动接入、元数据萃取与注册台账维护
│   ├── knowledge_base.py   # 本地知识库注册表与检索（多库定义 / 关键词检索）
│   ├── sync_skill_counts.py# 文档技能计数自动同步（13 个锚点）
│   ├── _test_registry.py   # 回归：台账 / 计数 / 占位 / 树成员一致性
│   ├── _test_failover.py   # 回归：落库容错三层（熔断 / 暂存 / 补传）
│   ├── _test_db_disabled.py # 回归：落库停用态（关闭时不写库 / 不刷错误日志 / 不消耗暂存，含变异检查）
│   ├── _test_doc_tree_guards.py # 守卫的守卫：破坏文档树必须让断言变红（防断言失效）
│   ├── hk_channel.py       # 远端主机自愈通道（直连 ↔ 国内跳板自动切换）
│   ├── hk_link_live.py     # Hermes→本地节点链路端到端在线检测与自检
│   ├── _test_hk_channel.py # 自愈通道回归测试（mock ssh）
│   ├── _test_deploy_guards.py # 回归：凭据清理的链接/副本两分支（含变异检查）
│   ├── untrusted_text.py    # 不可信文本消毒：注入形状检测 + 零宽/控制字符剥离 + 边界围栏
│   ├── aoci_inventory.py   # AOCI 项目规模探测、有效源码筛选与阈值判定引擎
│   ├── aoci_cognition.py   # AOCI 全局认知地图调度器、索引治理与生命周期中枢
│   ├── _test_aoci_cognition.py # 回归：AOCI 项目规模判定、资产初始化与契约守卫
│   ├── _test_untrusted_text.py # 回归：34 项（命中 11 条真实注入样本 / 不误报 8 条正常技术文本 / 变异检查）
│   ├── _test_conn_reuse.py  # 回归：连接复用守卫（复用确发生 / 池不泄漏 / 包装透传 / doctor 绕过池 / 变异检查）
│   ├── _test_mutex_guards.py # 回归：FileMutex 互斥守卫（活着的持有者不被抢 / 释放不误删他人锁 / 崩溃锁快速回收 / 变异检查）
│   ├── _test_concurrent_claim.py # 回归：真实并发互斥（8 进程同时认领：同任务恰好 1 个成功 / 不同任务全部成功且编号两两不同）
│   ├── _test_cli_smoke.py   # 回归：nm_register 全部子命令冒烟（不抛裸栈 / 退出码可判别 / check-file 冲突与非冲突两分支）
│   ├── _test_isolation.py   # 测试隔离闸门：把落库重定向到临时 SQLite（AUTO_SKILLS_DB_ISOLATE），跑回归不污染生产库
│   ├── _test_op_journal.py  # 回归：操作日志（隔离写入 / 坏行跳过 / 永不抛异常 / 四类事件登记契约）
│   ├── _test_skill_usage.py # 回归：内部技能调用统计（落点隔离 / 不存用户原话 / 永不抛异常 / 计数口径 / 跟随日志与库隔离）
│   ├── _test_agent_memory.py # 回归：私有记忆层（落点隔离 / 条目格式 / 导入白名单与幂等 / 导出 / 九类快照 / 五轨注入与分支过滤 / 项目 id 不合规拒绝落盘 / 落点跨轨与链接改道 / 严格读与编码 / 归档并集 / 未闭合备注头 / 归档增量隔离 / 归档剔除落盘与 dry-run 无副作用，178 项）
│   ├── _test_auto_sync_lock.py # 回归：撞锁不丢数据（有界等锁、上传锁只由 --auto 子进程持有且环境 token 不得绕过）/ 回执补轮只认前缀 / 关闭记忆同步时 pathspec 双闸
│   ├── _test_project_registry.py # 回归：项目登记库（真实 CLI 自动登记 / stdout 契约 / 身份合并 / 钩子不外抛 / 真实库零污染 / 重建）
│   ├── _test_silent_failures.py # 回归：静默失败守卫（失败必须出声且保持 best-effort；正常路径不得有噪音）
│   ├── _test_obsidian_import.py # 回归：知识库导入技能（模块可用 / frontmatter 引号安全 / 撞名点名 / 全失败必报 FAIL）
│   ├── _test_undefined_names.py # 回归：静态守卫——函数里用了但模块内从未定义/导入的名字（自带变异检查）
│   ├── _test_knowledge_base.py # 回归：知识库注册表（增删切换 / 检索命中 / 路径校验 / 单库迁移）
│   └── _test_hk_link_live.py # 本地节点链路自检单测（mock pm2 与 gateway）
├── tools/                  # 内部收拢的 50 大核心专业工具集
│   ├── using-superpowers/  # 【流程基座】动手前技能全盘扫描（第0步）
│   ├── skills-manager-cli/ # 【环境管理】驱动 skm 完成跨环境软链接修复与纳管
│   ├── codex-memory-guard/ # 【记忆守护】跨轮任务边界防护与关键记忆写入守卫
│   ├── nm-skills/          # 【协同防撞】多 Agent 原子任务排他认领、防同号冲突与工作台账 (v2.0)
│   ├── find-skills/        # 【技能获取】通过 npx skills 即时检索安装
│   ├── skill-discovery/    # 【技能评估】社区开源技能深度对比与选型
│   ├── skillnet/           # 【技能供应链】从项目代码/文档/日志沉淀提炼技能
│   ├── codebase-onboarding/# 【系统侦查】接手陌生仓库侦察与上手指南输出
│   ├── grill-me/           # 【需求施压】苏格拉底式极限压力质询与漏洞排查
│   ├── brainstorming/      # 【设计门禁】意图->需求->方案硬门禁对话（未获批不实施）
│   ├── markdown-viewer/    # 【架构图表】Mermaid时序图/流程图、Vega数据图表可视化
│   ├── 100x/               # 【原型流水线】一句话->经形式验证/截图取证/第二模型评审的原型 (8阶段+finish硬门禁)
│   ├── 100x-judge/         # 【第二模型评审】评审轮+逐条triage+复评，不新建
│   ├── 100x-solo/          # 【单模型全流程】禁子代理/第二模型，成文自我挑战代替评审
│   ├── executing-plans/      # 【计划执行】本会话按计划顺序实施；无子代理工具时的落地方式
│   ├── dispatching-parallel-agents/ # 【并行分派】2+ 互不依赖任务并行派给多代理
│   ├── subagent-driven-development/ # 【子代理开发】子代理承接计划里的独立任务并逐项验收
│   ├── test-driven-development/# 【测试驱动】TDD 红绿重构铁律：先写失败测试再编码
│   ├── ponytail/           # 【极简编码】YAGNI原则、标准库优先、无谓依赖消除
│   ├── cli-creator/        # 【工具构建】API/脚本/服务一键构建为工业级 CLI 工具
│   ├── jupyter-notebook/   # 【交互科研】Jupyter Notebook (.ipynb) 脚手架与数据实验
│   ├── systematic-debugging/# 【根因调试】4步系统性根因诊断环：复现->溯源->微创修复->防退化
│   ├── code-review/        # 【代码严审】5轴多维代码审查：正确性/安全/架构/复杂度/测试
│   ├── verification-before-completion/# 【完成前验证】证据先于断言：未跑验证不得声称完成
│   ├── receiving-code-review/# 【审查反馈】逐条回应 review 意见：不辩解、不打包、不同意要说理
│   ├── diagnosing-skills/  # 【故障诊断】技能未触发/落库无数据/任务重复：查轨迹表定位断点
│   ├── security-best-practices/ # 【安全防线】语言与框架特定安全漏洞与加固审计
│   ├── authorized-pentest-guard/ # 【攻防守卫】合法授权渗透、漏洞PoC与防误拒技术守卫
│   ├── playwright/         # 【端到端验证】真实浏览器自动化测试、表单录制与UI走查
│   ├── gh-fix-ci/          # 【交付保障】GitHub Actions CI/CD 流水线报错排查与自愈
│   ├── codex-project-closeout/ # 【交付收尾】工程收尾清单核验与知识沉淀
│   ├── team-handoff/       # 【协作交接】多 Agent 任务移交与复盘检查点
│   ├── memory-consolidate/ # 【记忆整理】长期事实梳理去重、冲突裁决与归档
│   ├── talk-like-girlfriend/# 【表达人格】口令门控女友人格（仅限 /gf 显式触发）
│   ├── caveman/            # 【极限紧凑】洞穴人极限 token 压缩模式（节约 65% tokens）
│   ├── no-negative-echo/   # 【干净输出】去除纠错痕迹与负面回声，保持交付纯粹
│   ├── incremental-implementation/ # 【增量实现】薄垂直切片：改一点/验一点/提交一点
│   ├── using-git-worktrees/ # 【物理隔离】并行 Agent 各用一个 worktree，不撞同一批文件
│   ├── requesting-code-review/ # 【请审查】给可验证上下文，而不是“帮我看看”
│   ├── writing-plans/       # 【计划】把方向拆成可验证可提交的步骤
│   ├── finishing-a-development-branch/ # 【收尾】合并前清单、合并形状与清理
│   ├── resolving-merge-conflicts/ # 【冲突】merge/rebase 冲突的五步解法与取舍记录
│   ├── writing-for-agents/ # 【元技能】写 SKILL.md / AGENTS.md 的七个杠杆
│   ├── research/           # 【调研】一手来源 + 每条声明带出处，沉淀成仓库文件
│   ├── domain-modeling/    # 【领域】术语表与 ADR，挑战用词、就地更新
│   ├── git-guardrails/     # 【防护】拦截 push/reset --hard/clean -f，含放行验证
│   ├── wizard/             # 【向导】带人走只有人能做的人工步骤，段段有判据
│   ├── retro/              # 【复盘】从会话倒推 agent 环境该怎么改；机械性违规建检查，判断题才写标准
│   ├── investigation-first/# 【调查纪律】先出「事实/推断/未知」三栏再下判断；走马观花不算调查
│   └── contradiction-analysis/# 【优先级判断】主要矛盾只能有一个；因果/根源/阶段三检验定主要方面
├── template/
│   └── SKILL.md            # 新技能纳管骨架模板 (--add 缺 SKILL.md 时按此生成)
└── references/
    ├── capability-map.md   # 50 大成员能力全景映射表与冲突优先级
    ├── 本机运维层.md        # 两个计划任务（部署看门狗 / 每日备份）与恢复演练
    └── AOCI认知索引升级架构计划.md # 待实施：规模触发、治理闭环与分阶段验收
```

---

## 📦 依赖 (Requirements)

只需要三个第三方包，其余全部走标准库：

```bash
# 首次运行第 0 步：按 requirements.txt 一次装齐（推荐）
python -m pip install -r requirements.txt
```

> **必须用 `python -m pip`，不要用裸 `pip`**：依赖是**按解释器**生效的，不是按项目。
> 机器上装多个 Python 时，裸 `pip` 命中的解释器常常不是真正跑脚本的那一个 ——
> 于是「明明装过依赖」却仍然报缺依赖。`python -m pip` 保证装进当前解释器；
> 不确定当前是哪个就 `python -c "import sys; print(sys.executable)"` 看一眼。

| 包 | 必需性 | 缺了会怎样 |
|---|---|---|
| `pyyaml` | **必需** | 配置文件无法解析 → 数据库与私有覆盖层设置全部不生效 |
| `pymysql` | 用数据库落库时必需 | 落库功能不可用（会明确报错并给出安装提示） |
| `cryptography` | 连 MySQL 8 时必需 | `caching_sha2_password` 认证缺少它，连库会报认证失败 |

> **为什么单独说明**：`config_manager.py` 早期在缺 `pyyaml` 时是**静默降级**的
> ——`load_config()` 直接跳过配置读取返回默认值，`database.enabled` 变成 `None`，
> 于是落库被判为「已禁用」。使用者看到的是「功能没生效」而不是「少了依赖」，
> 排查方向会被完全带偏。现在缺依赖会显式打印 `[WARN]` 与安装命令。

---

## 🤝 多 Agent 原子任务认领与排他防撞 (Native nm-skills)

在任何代码实施前，必须显式抢占独占任务锁：

```bash
# 1. 任务认领 (获得排他锁，默认租约 45 分钟；被抢占则硬性拦截并输出持有者与剩余租约)
python scripts/auto_router.py claim --task-id "TASK-AUTH-01" --task "重构系统认证逻辑" --client CODE --files "auth.py"

# 2. 查看看板 (查看当前谁在执行什么任务)
python scripts/auto_router.py board

# 3. 文件冲突前置检测 (检查文件是否被其他活跃 Agent 锁定占用)
python scripts/auto_router.py check-file --files "auth.py,router.py"

# 4. 长任务租约续期 (为当前正在进行的任务延长租约时长)
python scripts/auto_router.py renew --task-id "TASK-AUTH-01" --extend 60

# 5. 查看身份与当前锁感知
python scripts/auto_router.py whoami

# 6. 任务完成 (释放排他锁，追加详细工作日志与技能建议)
python scripts/auto_router.py done --task-id "TASK-AUTH-01" --changes "已完成认证模块重构" --files "auth.py"

# 7. 释放/放弃任务 (中途放弃或转交)
python scripts/auto_router.py release --task-id "TASK-AUTH-01" --reason "前置依赖未就绪"

# 8. 清理超时僵尸锁
python scripts/auto_router.py gc

# 9. 查看最近工作日志
python scripts/auto_router.py log --limit 15
```

---

## 🛠️ 全局配置中心与首次 Agent 启动引导 (Config & Wizard)

在 `config/` 目录下提供全局配置能力（默认下载时所有细节字段全为空）：
- **空配置模板**：`config/config.yaml` 与 `config/config.example.yaml`；
- **首次调用引导门禁**：任何 Agent 首次运行无论执行何种指令，系统均会优先辅助用户完成基础配置：
  1. 是否自动检查并下载公开 `auto-skills` 更新；
  2. 是否永远默认启用 `nm-skills` 在项目目录下建立执行登记（`agent_word/`）；
  3. 多渠道推送凭据（Server酱、企业微信、飞书、钉钉等）；
  4. 是否默认启用女朋友人格模式，若启用将自动从知识库（Obsidian/在线知识库）拉取人格温情特性；
  5. 是否建立并绑定至个人私有 Git 进化仓库（`<your-private-vault-repo>`）；
- **跨 Agent 智能扫描与连接**：配置完成后自动扫描本机所有 Agent 技能目录并建立互联同步。

```bash
# 启动配置向导
python scripts/auto_router.py setup

# 扫描并连接本机所有 Agent 环境（首次向导时自动执行）
python scripts/auto_router.py connect-agents

# 仓库更新后重新分发（改了本仓库必须跑这条）
python scripts/wizard_setup.py --deploy

# 只检查是否同步（陈旧 / 链接失效 / 残留凭据时 exit 1）
python scripts/wizard_setup.py --check-deploy

# 部署形态：链接（推荐，六根共用一份快照）或副本
python scripts/wizard_setup.py --link --mode link
python scripts/wizard_setup.py --unlink          # 退回独立副本
```

> **为什么需要 `--deploy`**：首次向导只执行一次，仓库之后的每次提交都不会自动分发。
> 实测过一次：六个 Agent 根（`.codex` / `.agents` / `.dsh` / `.workbuddy-ai` / `.claude` / `.cursor`）
> 的副本全部落后一个功能，每个 agent 都在跑旧代码，而没有任何提示。
>
> 用 `--link` 可改成链接形态：六个根共用一份快照，不会再出现
> 「有的根同步了、有的没同步」；快照里的三个凭据是**硬链接**（同一份数据），
> 改真源即刻全生效，不会留下带旧密码的副本。
>
> ⚠️ 凭据在链接路径下**仍是可读的**（`SKILL_ROOT/.evolution/secrets/` 经 Junction
> 指回真源）——这是设计使然：从链接根跑 `db_sync` 必须读得到，
> 否则落库链路会失效。**安全边界是文件权限（0600）与「只有一份」，
> 不是「链接路径读不到」**，不要按后者设想防护。
>
> （2026-10-02 变更：凭据从 `config/` 移到私有层 `.evolution/secrets/`，
> 随私人库多端同步；快照里不再放副本或硬链接，因此各 Agent 根的 `config/` 下
> 不会再出现凭据文件。）

---

## ⚡ 极速模式 (Fast-Path Token Saver)

```bash
# 自动复杂度判定 (默认)：小任务走极速模式，中大型任务拉起完整 SDLC
python scripts/auto_router.py "修改 README.md 中的版本号"

# 强制极速模式：节约 90%+ 上下文 Token
python scripts/auto_router.py --mode fast "修复 auth.py 中的语法错误"

# 强制完整模式：拉起全套 9 大生命周期阶段
python scripts/auto_router.py --mode full "重构用户认证微服务并编写 E2E 测试"
```

---

## 🐬 数据库存储、工具链自动落库与经验挖掘 (MySQL 8.4 Dedicated Sub-Account)

> **默认开启**：`database.enabled: true`。多 Agent 台账 / 审计留痕 / 经验挖掘开箱即用。
> 想彻底不发数据时，在 `.evolution/config.yaml` 把 `database.enabled` 改成 `false`，
> 或只关掉不需要的 `streams` 分项。
>
> **跑回归不会污染生产库**：测试脚本通过 `_test_isolation.py` 设置 `AUTO_SKILLS_DB_ISOLATE`，
> 把落库重定向到进程内的临时 SQLite（暂存与熔断状态一并隔离），进程结束即失效，
> 不改任何配置文件。隔离库自身有端到端自证（`python scripts/_test_isolation.py`：
> 六条流各写一行、upsert 幂等、零死信，全部读回来判定），避免"隔离配好了但其实写不进去"。

需要落库时，支持连接远程/内网 MySQL 8.4 数据库，配备权限最小化专用子账户，实现全链路操作无感落库与经验闭环：
- **权限安全隔离**：配置专用子账户（`auto_agent`），仅被赋予 `SELECT, INSERT, UPDATE, DELETE` 权限，杜绝 DROP/ALTER 等误操作或注入风险，防止权限污染；
- **全链路自动落库**（仅 `database.enabled: true` 时）：任务认领 (`nm_tasks`)、工作完成与日志 (`nm_work_logs`)、工具链调用轨迹 (`tool_execution_traces`)、技能资产台账 (`skill_registry`)、路由器审计 (`router_audit_logs`)、参考文献定义 (`academic_references`) 全自动异步持久化。工具链轨迹在 `auto_router.py` 每次路由、`nm_register.py` 每次认领/完成时自动写入；其他工具调用用 `auto_router.py trace <工具名> "<做了什么>"` 显式记录。落库失败写 `.evolution/db_sync_errors.log`，不再静默吞掉；
- **30天滚动清理机制**：自动定期清理超过 30 天的调用轨迹，保持云端存储的高性能与轻量化；
- **历史经验挖掘**：遇到类似技术报错或协作冲突时，从历史数据库中自动检索曾调用过的工具链与避坑经验（`lessons_learned`），杜绝重复踩坑。

```bash
# 查看数据库连接与五大表行数概况
python scripts/auto_router.py db --status

# 针对具体任务或报错检索过往成功经验
python scripts/auto_router.py exp "多 Agent 任务冲突"

# 查看最近 30 天工具调用排行榜与成功率统计
python scripts/auto_router.py exp --top-tools
```

---

## 📡 多渠道消息同步与任务广播 (Multi-Channel Sync Hub)

支持客户自主配置主流消息推送渠道，完成大型任务或 Git 提交时自动广播：
- **支持渠道**：Server酱 Turbo (微信)、企业微信群机器人、飞书机器人、钉钉机器人 (支持签名)、PushPlus、Telegram Bot、Bark (iOS)、自定义 Webhook。
- **客户自配置**：
  ```bash
  # 查看所有渠道状态
  python scripts/notify_push.py --config-list

  # 配置企业微信 / 飞书 / 钉钉
  python scripts/notify_push.py --config-set wecom "https://qyapi.weixin.qq.com/..."
  python scripts/notify_push.py --config-set feishu "https://open.feishu.cn/..."
  python scripts/notify_push.py --config-set dingtalk "https://oapi.dingtalk.com/..." "SEC_SECRET"

  # 启停渠道与联通测试
  python scripts/notify_push.py --enable wecom
  python scripts/notify_push.py --test
  ```

---

## 🧬 双轨私有进化与 Obsidian 知识库互通 (Dual-Track Evolution & Obsidian)

1. **双轨物理隔离**：
   - 公开上游核心（开源 Git 仓库）：标准工程与内置工具集；
   - 用户私有进化（`.evolution/` 目录）：独立 Git 仓库，存放个人习惯、私有技能与凭据；
   - **更新零风险**：上游 `git pull origin main` 绝不会覆盖或冲突你的私有进化资产！
2. **Obsidian 知识库自适应同步**：
   - 支持本地路径（如 `D:\ObsidianVault`）与在线知识库 URL（如 `https://your-wiki.example.com`）；
   - 支持填写访问密钥 / Bearer Token，**均可留空**；
   - **首次自适应判定**：自动探测本地知识库与 Git 关联，决定 `git_sync` / `local_folder` / `online_api` / `hybrid` 同步方式。
  ```bash
  # 自动侦测与查看状态
  python scripts/obsidian_bridge.py --status

  # 填入在线知识库与密钥 (可留空)
  python scripts/obsidian_bridge.py --set-online "https://your-wiki.example.com" --set-token "secret_token"
  
  # 清空在线配置回退至纯本地
  python scripts/obsidian_bridge.py --clear-online
  ```
3. **本地知识库：可定义多个，并且查得出来** (`scripts/knowledge_base.py`)：
   - 每个库有自己的名字、路径、类型（`obsidian` / `markdown` / `llm-wiki`）与只读标记；
   - 检索走字面关键词（不区分大小写），命中直接给 `文件:行号`，跳过 `.git` / `.obsidian` / `node_modules`；
   - 库定义存 `.evolution/knowledge_bases.json`（私有层，已被 `.gitignore` 排除：路径是本机信息）；
   - **老安装不用重配**：首次运行自动把 `obsidian_bridge` 的 `vault_path` 收编为默认库 `main`。
   ```bash
   # 定义 / 查看 / 切换
   python scripts/knowledge_base.py add notes "<另一个知识库目录>" --type markdown --desc "读书笔记"
   python scripts/knowledge_base.py list
   python scripts/knowledge_base.py use notes

   # 检查路径是否可用 + 每库 markdown 文件数
   python scripts/knowledge_base.py status

   # 检索（给文件:行号）
   python scripts/knowledge_base.py search "关键词" --limit 30
   ```

---

## 🔄 私有库双向同步与操作日志 (Private Sync & Op Journal)

### 两个方向

```bash
# 私有库 → 本机（换机器 / 别端推了新技能 / 回收配置）
python scripts/auto_router.py pull-private

# 本机 → 私有库（默认方向；装完技能、改完配置后留档）
python scripts/auto_router.py sync-private -m "feat: 新增某技能"
```

`--pull` 用 `git pull --rebase --autostash`，本地有未提交改动时也照样能拉，
多端同步不必先手工 stash。

### 操作日志：拉取 / 下载 / 上传 / 记忆都有记录

落盘位置 **`.evolution/journal/ops-<主机名>.jsonl`**（一行一条 JSON，追加写）：

| 事件 | 谁写 | 记了什么 |
|---|---|---|
| `repo.pull` | `sync_evolution.py --pull` | 前后 commit、涉及文件数、失败原因 |
| `repo.push` | `sync_evolution.py`（每次同步） | commit sha、改动文件数、是否真的推上去了 |
| `skill.download` | `tool_onboarder.py` / `obsidian_bridge.py` | 技能名、来源路径、装到哪、是否覆盖 |
| `memory` | `journal --note` | 结论 / 标签 / 来源 |

```bash
python scripts/auto_router.py journal --tail 20     # 最近 20 条
python scripts/auto_router.py journal --stats       # 按事件名聚合
python scripts/auto_router.py journal --grep 技能    # 关键字检索
python scripts/auto_router.py journal --note "某个结论" --tags 约定
```

三个设计取舍：

- **每台机器一个日志文件**：私有库跨端同步，同一个文件被多端追加会在 git 里冲突；
  按主机名分文件后多端历史都能查、又只在本地追加。所以 `journal/` 不在私有库的 `.gitignore` 里。
- **日志失败不影响主流程**：`record()` 吞异常返回 `False`，一条记录没有一次同步重要。
- **失败也记**：`ok=False` + `error` 让「没同步」和「同步失败」事后能分清。

### 项目登记库：换 Agent、换机器也能接手

`agent_word/` 只记「本机本仓库这个任务谁在做」。换 Agent / 换机器时真正要问的是：
这个项目干什么、上一轮停在哪、哪台机器跑的、推没推到 GitHub。这些由
**`.evolution/registry/`**（随私有库上云）回答，且**不需要谁记得登记**——它挂在必经路径上：

| 触发点 | 阶段 |
|---|---|
| `auto_router.py` 路由判定 | `route` |
| `nm_register` 认领（成功/被占/文件冲突都记） | `claim` |
| `nm_register` 完成 / 释放 | `done` / `release` |
| `sync_evolution.py` 推送成功 | `push`（推到哪个库、哪个 commit） |

```bash
python scripts/project_registry.py find 点餐          # 模糊检索（别名都能命中）
python scripts/project_registry.py show --project .    # 接手摘要
python scripts/project_registry.py rebuild             # 视图冲突时从事件流重算
python scripts/project_registry.py doctor
```

三个要点：**事件流只追加、其余全是派生视图**（冲突重建即可）；**`pid` 只由 git 远端/路径
派生、不含项目名**（同一个仓库在两台机器克隆会合并成同一个项目）；**一机一文件**
（`events-<host>.jsonl`），`.gitignore` 只排除本机推送水位与失败留痕。

---

## 🧠 跨 Agent 私有记忆层 (Shared Agent Memory)

DSH / Codex / Claude / Cursor / Gemini 各自把记忆写在自己家目录里，换 agent 就换一份记忆。
`scripts/agent_memory.py` 把记忆放进私有层 `.evolution/memory/`（私有库 `skills-Management`），
所有 agent 共用一套：

```bash
python scripts/agent_memory.py status          # 落点 / 文件数 / 同步开关
python scripts/agent_memory.py read memory     # 读全局长期记忆
python scripts/agent_memory.py append daily --text "今天做了什么"
python scripts/agent_memory.py search 关键词    # 跨文件搜索
python scripts/agent_memory.py import          # 从 agent 目录导入（幂等）
```

三条要点：

- **白名单导入**：只收 `MEMORY.md` / `USER.md` / `*-archive.md` / `TODOS-*.md` / `daily/*.md` /
  `projects/<id>/{MEMORY,KEY}*.md`。`prompts.json`(9.9MB)、`*.bak-*`、`session-orch/`、项目级嵌套 `.git`
  一律不进私有库（会撑爆，或在 git 里变成子仓库引用）。
- **跨端同步默认关闭，本机已开**：开关是 `.evolution/memory/config.yaml` 的 `sync.enabled`。它随私有库
  同步，属**全局开关**——克隆本库的新机器一落地就是库里记的值（现为 `true`）。关闭时
  有两道闸：`.git/info/exclude` 里写 `memory/`（本机生效、不动共享 `.gitignore`），**外加 pathspec
  `:(exclude)memory` 同时作用在 `git add -A` 与 `git status` 上**。第二道是必需的——`info/exclude`
  只对未跟踪文件有效，`memory/` 一旦入库（开过同步就是已跟踪），关开关也拦不住 `git add -A`。
- **打开后，「调用即推送」会把 DSH 的九类记忆一起带上私有库**：每轮同步在 `git add -A` 之前先跑
  `agent_memory.pull_from_dsh(journal=False)`，把项目日志 `projects/<id>/MEMORY.md`、`KEY.md`、
  `KEY-archive.md`、`daily/*.md`、`USER.md`、`MEMORY.md`、`USER-archive.md`、`MEMORY-archive.md`、
  `AGENTS.md` 快照进 `memory/` 再一起提交推送。`journal=False` 是硬约束（日志本身要被提交，
  写早了一步就会让每轮都「看起来有改动」）；改动判定先比内容再比 mtime（DSH 每轮重写当天日志）。
- **格式与 DSH 一致**：`[id:xxxxxxxx] [YYYY-MM-DD] [git <分支>] 正文`，条目之间单独一行 `§`，两边读同一份文件不打架。

### 五轨能力：分层注入 / 分支感知 / 归档

| 轨 | 文件 | 注入 | 用途 |
|---|---|---|---|
| user | `USER.md`（+`USER-archive.md`） | 每会话 | 用户偏好 |
| memory | `MEMORY.md`（+`MEMORY-archive.md`） | 每会话 | 全局事实 |
| key | `projects/<id>/KEY.md`（+`KEY-archive.md`） | 仅当前项目、按分支过滤 | 项目约定 |
| project | `projects/<id>/MEMORY.md` | 不注入 | 进展流水 |
| daily | `daily/<date>.md` | 不注入 | 当天日报 |

```bash
python scripts/agent_memory.py inject --project . --budget 6000     # 会话开头注入段
python scripts/agent_memory.py inject --json --branch dev            # 按分支过滤 KEY
python scripts/agent_memory.py append key --project . --text "..." --branch dev
python scripts/agent_memory.py archive memory <id或完整正文>          # 移到归档轨
python scripts/agent_memory.py delete memory <id或完整正文>           # 精确删除
```
条目 `[git <分支>]` 可缺省=全部分支可见；`inject` 只有在**不传** `--branch` 时才自动探测，
显式传 `--branch ""` 表示「按未知分支处理」（只注入无标记条目）。归档/删除按 **8 位 id** /
**整条原文** / **去前缀后的完整正文** 三种精确匹配（子串不算），预算按字符从最新往回取、超了标
`truncated`。

归档与删除都是**持久**的：`import` 会剔除已归档（`*-archive.md`）与已删除（`tombstones.jsonl`
墓碑，随私有库同步）的条目，否则下一次「调用即推送」就把它们从源侧原样拉回来。`daily/` 与
`AGENTS.md` 不按 `§` 分条，`delete` 直接拒绝——删一条会等于清空整日日志。

本机实测（2026-12-01）：私有库现跟踪 134 个记忆文件 —— 77 篇日记、48 个项目文件
（`KEY.md` / `MEMORY.md` / `KEY-archive.md`）、全局记忆与用户档案各含归档轨、共享 `AGENTS.md`；
连续两次同步第二次零提交（幂等）；新建一条项目 `KEY.md` 后一次同步即上云、HEAD 与 origin 齐平。

---

## 📜 许可证 (License)

本项目基于 [MIT License](LICENSE) 开源发布。内部收拢的成员技能遵循其各自原始开源协议。
