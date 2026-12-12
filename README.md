<div align="center">

# auto-skills

**让多个 AI 编程代理在同一个仓库里协作，而不是互相踩踏。**

50 个工程技能 · 一份排他任务队列 · 一条从需求到收尾的流水线
装一次，Codex / Claude Code / Cursor / DSH / Gemini 读的是同一份状态。

[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Zero Missing Members](https://img.shields.io/badge/Members-50%20Self--Contained-brightgreen.svg)]()
[![Agent Skills](https://img.shields.io/badge/Agent%20Skills-Standard-green.svg)](https://agentskills.io/)
[![Runtime deps](https://img.shields.io/badge/runtime%20deps-3%20only-informational.svg)](requirements.txt)

</div>

<img src="assets/cover.svg" alt="auto-skills — shared workflow for AI agents.">

> **给多个 coding agent 共用的一套技能与状态。** 50 个工程技能、一份排他任务队列、
> SDLC 阶段门禁都落在仓库旁的磁盘目录里，任意 agent 读写同一份；换工具不丢上下文，并发不抢同一件事。

---

## 这是什么

一个装在工程旁边的**编排层**。它不替代你的 agent，而是给所有 agent 一份共享状态：

- **50 个工程技能**，每个都是独立 `SKILL.md`，按需加载，不一次性塞进上下文；
- **一份排他任务队列**——谁在做、做到哪、锁没锁，写在磁盘上，换个 agent 也读得到；
- **一条 SDLC 流水线**——该澄清时澄清、该写测试时写测试、该收尾时收尾，而不是直接在主分支敲代码。

它自己也是技能：任何能读 `SKILL.md` 的 agent（Codex / Claude Code / Cursor / DeepSeek Harness /
Gemini CLI / WorkBuddy…）都能调用它。

## 它解决什么

当你机器上装了五十个技能、同时跑两三个 agent 时，会发生四件事：

| 症状 | 具体表现 | auto-skills 的做法 |
|---|---|---|
| **撞车** | 两个 agent 同时发现同一个 bug，各改各的，提交打起来 | 动手前必须 `claim` 抢占独占锁，被占用就硬性拦截并报出持有者与剩余租约 |
| **撞号** | 没有全局互斥，两边分配出同一个任务号（同号 015、016） | 编号分配走互斥锁，严格单调递增 |
| **跳步** | 不澄清需求、不设计、不写测试，直接改主分支 | 路由按复杂度分档，中大型任务拉起完整阶段门禁 |
| **断层** | 多轮之后忘了做到哪，换个 agent 从零开始 | `agent_word/` 台账 + `.evolution/registry/` 项目登记，挂在必经路径上自动记 |

## 五个核心

| | 能力 | 一句话 |
|---|---|---|
| 1 | **排他任务台账**（nm-skills） | 认领 / 看板 / 文件冲突前置检测 / 租约续期 / 完成或放弃，全套走脚本 |
| 2 | **技能路由** | 按意图从 50 个成员里挑，带否决与档位，不是关键词垃圾桶 |
| 3 | **SDLC 门禁** | 澄清 → 计划 → 实现 → 验证 → 审查 → 收尾，小任务自动走极速档 |
| 4 | **私有层隔离** | `.evolution/` 是独立 git 仓库，上游 `git pull` 永不动它 |
| 5 | **可选落库与通知** | MySQL / SQLite 旁路记录 + 微信 / 飞书 / 企微 / 钉钉广播，全可选 |

- **自洽收拢 50 个高星通用技能**：你只需输入任务意图，调度引擎将自动为你生成端到端的执行流水线，
  并严格保证各阶段的硬门禁——不是让你先挑技能再动手。

## 3 分钟跑起来

```bash
# 1. 拿到它
git clone https://github.com/t-yang-only/auto-skills.git
cd auto-skills

# 2. 装依赖（三个包，其余全走标准库）
python -m pip install -r requirements.txt

# 3. 首次向导：连 Agent、定私有库、选通知渠道
python scripts/auto_router.py setup

# 4. 走第一条：它会告诉你选中了哪个成员、为什么
python scripts/auto_router.py "帮我修一下 auth.py 里的语法错误"
```

第 4 条只做判断、不改代码。真要动手时，先抢锁：

```bash
# 动手前：独占认领（默认租约 45 分钟，被占用则硬性拦截）
python scripts/auto_router.py claim --task-id "TASK-AUTH-01" --task "重构认证逻辑" \
    --client CODE --files "auth.py"

# 谁在干什么
python scripts/auto_router.py board

# 做完：释放锁 + 追加工作日志
python scripts/auto_router.py done --task-id "TASK-AUTH-01" \
    --changes "完成认证模块重构" --files "auth.py"
```

> **必须用 `python -m pip`，不要用裸 `pip`。** 依赖按解释器生效；机器上装了多个 Python 时，
> 裸 `pip` 命中的常常不是真正跑脚本的那一个，于是「明明装过」却仍然报缺依赖。
> 不确定当前是哪个：`python -c "import sys; print(sys.executable)"`。

## 它怎么判断该走哪条路

路由不是关键词匹配。它按三件事决定：

1. **档位**——小改走 `fast`（省 90% 上下文），中型走默认，大型拉起 `full` 全阶段；
2. **成员**——50 个成员各有触发词，匹配原文与「中英交界已归一」两份文本，取更长命中；
3. **否决**——命中还要过一层否决：「帮我检查这段代码有没有安全漏洞」是安全审查，不是代码评审；
   「这个分支做完了准备合并」是收尾，不是 worktree。

```bash
python scripts/auto_router.py "修改 README 里的版本号"        # 自动判定 → 极速档
python scripts/auto_router.py --mode fast "修 auth.py 语法错误"
python scripts/auto_router.py --mode full "重构认证微服务并写 E2E 测试"
```

按名字点单也认：`python scripts/auto_router.py "/retro 回顾这次会话"`。

## 50 个成员

| 分组 | 成员 |
|---|---|
| **编排与协同** | `nm-skills` · `team-handoff` · `dispatching-parallel-agents` · `subagent-driven-development` · `using-superpowers` · `skills-manager-cli` |
| **交付流水线** | `brainstorming` · `writing-plans` · `executing-plans` · `incremental-implementation` · `test-driven-development` · `verification-before-completion` · `finishing-a-development-branch` · `retro` |
| **质量与审查** | `code-review` · `requesting-code-review` · `receiving-code-review` · `ponytail` · `no-negative-echo` · `contradiction-analysis` · `investigation-first` · `systematic-debugging` · `research` · `domain-modeling` · `grill-me` |
| **原型与验证** | `100x` · `100x-judge` · `100x-solo` |
| **安全** | `security-best-practices` · `authorized-pentest-guard` · `git-guardrails` |
| **Git 协作** | `using-git-worktrees` · `resolving-merge-conflicts` · `gh-fix-ci` |
| **技能生态** | `find-skills` · `skill-discovery` · `skillnet` · `diagnosing-skills` · `writing-for-agents` |
| **记忆与交接** | `codex-memory-guard` · `codex-project-closeout` · `memory-consolidate` |
| **工具与产出** | `cli-creator` · `playwright` · `jupyter-notebook` · `markdown-viewer` · `codebase-onboarding` · `wizard` |
| **表达模式** | `caveman` · `talk-like-girlfriend` |

每个成员的触发条件、边界与判据都在自己的 `tools/<name>/SKILL.md` 里；机器可读清单是
[`tools/registry.json`](tools/registry.json)。下面是完整目录树。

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
│   ├── skill_catalog.py    # 路由与项目说明共用的内置成员、私有扩展和多根寻址
│   ├── auto_router.py      # v3.0 智能多根自适应寻址、任务分级与协同命令分发器
│   ├── db_sync.py          # 数据库存储与全链路自动落库引擎 (MySQL 8.4 专有子账户支持)
│   ├── experience_mining.py# 历史工具链调用与经验挖掘沉淀引擎 (30天滚动清理)
│   ├── config_manager.py   # 全局配置管理与双轨自适应合并引擎
│   ├── wizard_setup.py     # 首次调用配置向导与跨 Agent 自动连接集成器
│   ├── pull_persona_traits.py # 从知识库自适应拉取女友人格定义与温情特性
│   ├── nm_register.py      # 原生内置：多 Agent 原子任务认领、排他租约锁与台账维护
│   ├── sync_evolution.py   # 用户个人私有 Git 仓库自动同步与推送引擎（--pull 拉取 / 默认推送）
│   ├── private_repo.py     # 私有库可选能力：PROJECT.md + TIMELINE.md + 首次提醒/同意才建
│   ├── _test_private_repo.py  # 回归：私有库项目说明与时间线、提醒限频、未同意不建
│   ├── runtime_io.py       # 操作日志与技能统计的公共字段、JSONL 追加及落库错误记录
│   ├── op_journal.py       # 操作日志：私有库拉取、技能下载、技能卸载、上传私有库、记忆五类动作的追加记录与查询
│   ├── skill_usage.py      # 内部子技能调用统计：每次路由派发了哪几个成员、各被派发多少次（--days/--json/--top），落 .evolution/stats/；每记一次即自动推送私有库（sync_evolution.auto_sync_private_evolution，后台执行不阻塞调用）
│   ├── agent_memory.py     # 跨 agent 私有记忆层：五轨（user/memory/key/project/daily）读写 + 分层注入 + 分支过滤 + 归档/删除 + 导入导出
│   ├── project_registry.py # 跨 Agent 项目登记库：每次调用自动登记（模糊名/核心要点/阶段/机器指纹/推送回执），换 Agent 或换机器可接手
│   ├── notify_push.py      # 多渠道消息同步中心 (支持 8 大主流推送渠道)
│   ├── git_push_notify.py  # 自动化 Git 提交、推送与多渠道广播联动
│   ├── obsidian_bridge.py  # Obsidian 本地/在线双模知识库自适应同步桥梁
│   ├── init_evolution_vault.py # 个人私有双轨进化仓库初始化向导
│   ├── tool_onboarder.py   # 新技能接入：写盘前质量门禁（缺 SKILL.md / BOM / 占位 description / 隐藏字符）+ 台账维护 + --remove 回滚
│   ├── skill_contract.py   # description 契约词表（触发条件 / 弱表述 / 占位正则）——判据与纳管门禁共用同一份
│   ├── knowledge_base.py   # 本地知识库注册表与检索（多库定义 / 关键词检索）
│   ├── sync_skill_counts.py# 文档技能计数自动同步（13 个锚点）
│   ├── _test_registry.py   # 回归：台账 / 计数 / 占位 / 树成员一致性
│   ├── _test_onboarder_gate.py # 回归：54 项（门禁阻断/放行矩阵 / 写盘前拒绝且 copytree 未被调用 / 名字与落点越界 / 符号链接·junction·悬空链接·自指·自环链接的卸载与覆盖闸 / 重解析标签只认 symlink·mount point / --category 四种 frontmatter 写法的持久性 / 源路径与落点的自环解析拒绝 / 目标删不掉时的拷贝失败收敛 / scan_dir 不跟随链接 / 源与目标互相包含时拒绝且源不被删 / 台账刷新失败不抛栈且技能已落盘）
│   ├── _test_failover.py   # 回归：落库容错三层（熔断 / 暂存 / 补传）
│   ├── _test_db_disabled.py # 回归：落库停用态（关闭时不写库 / 不刷错误日志 / 不消耗暂存，含变异检查）
│   ├── _test_doc_tree_guards.py # 守卫的守卫：破坏文档树必须让断言变红（防断言失效）
│   ├── hk_channel.py       # 远端主机自愈通道（直连 ↔ 国内跳板自动切换）
│   ├── hk_link_live.py     # Hermes→本地节点链路端到端在线检测与自检
│   ├── _test_hk_channel.py # 自愈通道回归测试（mock ssh）
│   ├── _test_deploy_guards.py # 回归：凭据清理的链接/副本两分支 / _is_junction 不误判云端占位 / 悬空链接重建（含变异检查）
│   ├── _test_discovery_fallback.py # 文档判据：发现链上游整体不可用（502/503）时必须换异构通道（降级与主路径同源＝无效降级；逐表不变式）
│   ├── _doc_tables.py      # 判据辅助：只读「顶层决策表」的扫描器（围栏/注释屏蔽·容器结束处一并结束 + 分隔行/列数校验 + 四条结构约束：嵌套=凡不在第 0 列的含竖线行一律报·行首标签·缺竖线·懒续写）；表样例请放**第 0 列的围栏**里（容器内围栏与引用内围栏仍按已知误报处理）
│   ├── _test_doc_tables.py # 回归：405 项（含 18 条 markdown-it 对拍加固；纯标准库环境 387 项，缺包时对拍/fuzz 以退出码 3 跳过而非 0）（Type 1 块随容器结束·非 1 起始有序列表不打断段落 / 围栏与注释屏蔽·容器结束处一并结束 / 分隔行与列数校验 / 四条结构约束 / 广覆盖与已知误报（缩进代码块里的表样例改用围栏） / 引用前缀夹空白（`>  > |`）不漏过 / 自闭合空注释与类型 3 HTML 块 / 多行段懒续写幽灵表 / 围栏容器边界（项内围栏按内容列收尾·Type 1 块内围栏行不算围栏） / 多层容器表行（`> - >|a|`） / 行内注释闭合残留表行 / 围栏状态机（列表内容列栈·列表标记同行围栏·Type 1 HTML 块） / 内层列表不覆盖外层内容列 / 幽灵表照旧由 G4 报出 / 引用内整行 HTML 标签不判懒续写（Type 7 除外） / 退层再入栈 / 引用深度逐层 / 非 ASCII 空白分隔行 / 空列表项内容列 / 标记后 >=5 列空白 / 非 1 起始有序列表 / 引用前缀与前导 TAB 展开 / HTML 块状态（Type 3/5/6/7 到空行或终止串） / `>` 后可选空格不计入缩进 / 非 ASCII 空白分隔行 / 逐表起始行比对（防总数相抵式假绿） / 裸表行是段落（Type 7 不打断） / 分隔行字符白名单 / 裸分隔行诊断 / 闭标签打断段落 / para_open 状态清零 / `>` 后可选空白统一口径 / 裸分隔行诊断列数条件 / G5 裸分隔行单列表守卫（已接入 evaluate） / G5 精确化（单横线是 Setext·四空格缩进·表后分隔线·懒续写前一行·HTML 块前一行·已切出表的行） / G1 容器剥离（多颗列表标记·引用内列表·注释内围栏） / G2 行首 HTML 完备性（不完整标签不开块） / 变异检查 / G6 未闭合 HTML 块（列表项内 `<pre>` 吞到 EOF） / JS trim 口径（尾随 `\x1c`/`\x85` 不剥） / Type 1 残缺标签（`<pre` 无 `>`） / 项内容为 HTML 块（`- <pre>` / `- <span>` / `- <div>`，含同行闭符）是真表 / G6 只报容器内的表（项外顶格表不算幽灵表） / 项内缩进段落续行（`  ---`、`  # h` 之后接 `  z`） / 顶格未闭合围栏与屏蔽引用行 / md 对拍自检（可导入 markdown-it 时逐形状核对真值） / 真实文档零违规 / 第 138 轮十一形状（HTML 块生命周期·嵌套列表围栏下界·引用内段落态·段首项体带入·Setext 边界） / 第 139 轮段落归属闸（非 1 有序标记只在顶层段落里才是续行·标记同行的 `<pre>` 是行内 HTML） / 第 147 轮交叉网格两族（围栏开启行作下划线上方·空列表项不承载段落·G4 与解析层同口径；同族 65 条已知缺口登记在 parity 清单 / 13 条已知债务台账（agy 独立复核的证伪形状，钉住幽灵↔静默方向，修好后必须改成真值并移入正向） / 第 149 轮 codex 复核（4,979 去重形状）抓到的三个收紧边界：围栏**闭合对**与非 1 起始有序项不得判「无段落」、缩进 ≥4 的三反引号围栏是缩进代码（原写法造成 85 个幽灵表 / 59 个六守卫全空，已修）））
│   ├── _test_md_parity.py  # 对拍：与 markdown-it 逐形状对齐（第 146 轮清零最后 4 条已知静默：同深度段落回扫 + 列表项内容列边界 + 空白行口径 + 上方开 HTML 块时归还懒续判定权；231 手写形状 + 240 交叉网格；六守卫全接入（含 bare_sep）+ mask 桶断言为 0（parity 与网格两处都查「漏表时守卫必须命中表头行」，注入无关命中不能蒙混）；**新增静默 0**（已知静默已清零：第 146 轮同深度段落回扫修掉最后 4 条）/ 幽灵 23 / 误报 31 / 超额 13；第 149 轮补 6 条「围栏成对闭合 / 引用内缩进 4 列伪围栏」形状（codex 4979 形状复核指出的网格缺维），R149h 计入已知幽灵；第 151 轮钉住「空有序项」两向（有段落时是段落续行、无段落时开空列表，只判一向会造幽灵或静默，双向变异各被抓住；第 151 轮撤掉围栏档「未闭合」收紧（agy 第 4 轮 20 条形状实测：收紧版 14 错含 11 条六守卫全空静默、无收紧版仅 4 条幽灵），按「静默不可接受、幽灵可记账」取舍并全部入台账），静默只允许缩小；网格段复用同一份 GUARDS 并钉住「静默必须 0」「mask 必须 0」「幽灵只许 setext_item 族、上限 5」；第 147 轮新增 260 形状交叉网格（4 前缀 × 13 上方行 × 5 下划线）：静默 93→65、幽灵 0，剩余同族缺口根因＝「吞行型块 vs 点状块」未建模（三个单点谓词变体各新造 10/16/21 条幽灵），留作债务）
│   ├── _test_md_fuzz.py    # 随机对拍（固定种子 4×700 + 前缀/裸标记定向）：静默漏过 0 / 幽灵表 0 / 崩溃 0，用来发现人没想到的组合
│   ├── untrusted_text.py    # 不可信文本消毒：注入形状检测 + 零宽/控制字符剥离 + 边界围栏
│   ├── aoci_inventory.py   # AOCI 项目规模探测、有效源码筛选与阈值判定引擎
│   ├── aoci_cognition.py   # AOCI 全局认知地图调度器、索引治理与生命周期中枢
│   ├── _test_aoci_cognition.py # 回归：AOCI 项目规模判定、资产初始化与契约守卫
│   ├── _test_untrusted_text.py # 回归：34 项（命中 11 条真实注入样本 / 不误报 8 条正常技术文本 / 变异检查）
│   ├── _test_conn_reuse.py  # 回归：连接复用守卫（复用确发生 / 池不泄漏 / 包装透传 / doctor 绕过池 / 变异检查）
│   ├── _test_mutex_guards.py # 回归：FileMutex 互斥守卫（活着的持有者不被抢 / 释放不误删他人锁 / 崩溃锁快速回收 / 变异检查）
│   ├── _test_r12_hardening.py # 回归：协调锁回收/释放守卫重试·含 # 任务 ID·非法过期时间与 TTL·结构化凭据脱敏（157 项）
│   ├── _test_concurrent_claim.py # 回归：真实并发互斥（8 进程同时认领：同任务恰好 1 个成功 / 不同任务全部成功且编号两两不同）
│   ├── _test_cli_smoke.py   # 回归：nm_register 全部子命令冒烟（不抛裸栈 / 退出码可判别 / check-file 冲突与非冲突两分支）
│   ├── _test_isolation.py   # 测试隔离闸门：把落库重定向到临时 SQLite（AUTO_SKILLS_DB_ISOLATE），跑回归不污染生产库
│   ├── _test_op_journal.py  # 回归：操作日志（隔离写入 / 坏行跳过 / 永不抛异常 / 五类事件登记契约）
│   ├── _test_skill_usage.py # 回归：内部技能调用统计（落点隔离 / 不存用户原话 / 永不抛异常 / 计数口径 / 跟随日志与库隔离）
│   ├── _test_agent_memory.py # 回归：私有记忆层（落点隔离 / 条目格式 / 导入白名单与幂等 / 导出 / 九类快照 / 五轨注入与分支过滤 / 项目 id 不合规拒绝落盘 / 落点跨轨与链接改道 / 严格读与编码 / 归档并集 / 未闭合备注头 / 归档增量隔离 / 归档剔除落盘与 dry-run 无副作用 / search 作用域别名与路径段边界 / 读失败不冒充「空」的退出码 / 安全文件名与设备名 / 搜索枚举与作用域失败的退出码 / 落点被拒不静默 / junction 锁与悬空 junction / 目录位悬空链接与非链接重解析点 / 较旧快照只做删除对齐（不抹本地新增）/ 悬空项目目录枚举失败与自环记忆根不崩，262 项）
│   ├── _test_auto_sync_lock.py # 回归：撞锁不丢数据（有界等锁、上传锁只由 --auto 子进程持有且环境 token 不得绕过）/ 回执补轮只认前缀 / 关闭记忆同步时 pathspec 双闸
│   ├── _test_project_registry.py # 回归：项目登记库（真实 CLI 自动登记 / stdout 契约 / 身份合并 / 钩子不外抛 / 真实库零污染 / 重建 / 链接形态目录不被认作项目）
│   ├── _test_registry_redact.py  # 回归：登记库脱敏契约（字段级 fail-closed / 正常文本逐字符不变 / 幂等 / 完整识别先于截断 / 嵌套键与调用方传参同规则）
│   ├── _test_silent_failures.py # 回归：静默失败守卫（失败必须出声且保持 best-effort；正常路径不得有噪音）
│   ├── _test_obsidian_import.py # 回归：知识库导入技能（模块可用 / frontmatter 引号安全 / 撞名点名 / 全失败必报 FAIL）
│   ├── _test_check_surface.py # 回归：no-negative-echo 路径守卫（重解析标签只认 symlink·mount point / 云端占位是普通目录 / 标签缺失 fail-closed / 入口与祖先校验方向不反）
│   ├── _test_ledger_isolation.py # 回归：调用账本隔离链（STATS/REGISTRY/JOURNAL/DB_ISOLATE 四级优先级 · 空白值不照收；目录变量支持 ~/ 与相对路径（expanduser+resolve），DB_ISOLATE 必须绝对路径 · 碰 auto_router/nm_register/wizard_setup/tool_onboarder 或直接调 record_route/record_invocation 即需隔离（只读/注释引用逐条豁免，豁免须给理由并接受防腐检查））
│   ├── _test_member_contract.py # 回归：成员「按名字可调用」契约（寻址到可读 SKILL.md / frontmatter 是合法 YAML 且 name 与成员名一致 / description 可用 / 名唯一且不含空白与路径分隔符 / 路由层 /名 与可辨识裸名都必派到自己 · 否定点名不派（先别/请勿/禁止/停止/就别/都别/已禁止等必须压住，判别/分别/临别/没停止不得误杀）· 路径与 URL（含文件路径）里的名字既不算点名也不是能力 · 人格层按成员退出不连坐（含中文别名与 stop 写法）· 单点名头条不被「比较/还是/类似」压掉、真对比问句也不替用户选 · 求/哪里有/推荐 类找技能必须落到 find-skills · 输入自带占位符形态不得崩溃 · 造技能 / 找技能兜底都不得绕过否决（两道闸缺一不可） · 占位符在定长窗口判定前压成单字符（风格限定不得因此假升档） · 对比 / 否决 / 丢成员三处判定一律吃掩码文本 · 分别直连名字与「不要 / 不能停止使用」不得误杀 · 去重叠必须登记同一成员的全部出现位置 · Windows 反斜杠路径里的成员名不是能力 · 人格退出的别名全覆盖（girlfriend mode / 别再当女朋友 / 极简模式） · URL 后紧连的中文按「路径段 / 查询串」分流回吐（路径段遇到 \/ 后整段中文仍算路径、查询串里短参数值不回吐、≥4 字整段中文回吐），`?` 在句尾时按路径段处理 · 邮箱 / 文件名里的成员名不算第二个成员 · 否定 skillnet 后找技能仍落 find-skills（不需要 / 没必要 / 别再 / 不让 / 别去用） · 「不用 / 不需要 / 没必要 / 别再 / 不应该 + 停止使用」是继续用，不得误杀被点的成员 · 纯风格限定的三个守卫（含 `/成员` 即点单、动词带宾语即真活、裸「做」仍算限定） · 并列判定与人格退出一律吃掩码文本 · 「不用 / 别使用 skillnet」也是否定（后顾曾检查错位） · URL 后接的汉语句子按句法助词识别回吐（查询串里接着写也算） · 中文路径段本身留掩码、后段路径与查询串不算正文 · 英文词界（client / click 不是 cli，`/100x-solo` 不是 100x，邮箱与文件名里的成员名不算点名） · 档位与 persona_off 吃掩码（URL 文本不计字数） · 非 ASCII 文件路径整段掩码 · 「不要再 / 不用再 + 停止」是继续用 · 对比问句的头条不得压在被对比的成员上 · 风格限定的「动词+宾语」守卫覆盖 审/查/看/读/搜/找/排/优化/分析/调试/评估 · 「不想写单元测试 / 不想头脑风暴 / 不想跑测试」是明确不要，不得反向派 TDD / brainstorming（对照句仍要派） · 界面类与 `exit code`/退出码的排障要命中 systematic-debugging，但裸「没反应」不得把非软件对象判成排障 · `return/status code` 不是写代码；`跑pytest报错` 归排障 · 查询串里的中文按「值位」判：值直接是中文就留掩码（`?err=严重报错` 不得否决点名成员），值已被数字占过才回吐 · URL/路径首段的中文只在中段是纯字母时才当正文（`退出女友1`、`报错v2` 仍算路径） · 短前缀 URL（`ftp://x`、`www.t.c`）与 2 段中文路径同样要掩）
│   ├── _test_undefined_names.py # 回归：静态守卫——函数里用了但模块内从未定义/导入的名字（自带变异检查）
│   ├── _test_runtime_helpers.py # 回归：路径配置、私有登记开关与缺依赖时的输出
│   ├── _test_exit_codes.py # 回归：退出码契约——连不上/推不上/凭据清不掉/链接指错/配置没写进都必须非零退出；坏覆盖层拒绝被覆盖、冷写与「读成功后才坏」同样不许覆写、两层链接守卫同口径、悬空链接不许崩、覆盖层硬链接与配置目录链接同样拦、硬链接数进签名（删掉层外入口或缓存后新增硬链接都立刻失效）、技能根按「启动基线 + 不可解析前缀」判漂移（任意深度换链/自环 junction/整树搬走都拒；重绑必须走 bind_skill_root，修复后同进程自愈）、基础层读写都不认任何链接/硬链接（含所在目录）、技能根与 .dist 自身是链接一律拒、覆盖层目录链接只放行 --link 快照布局、目录形态进缓存签名（含快照落点目录与规范化路径，磁盘未变时必须命中缓存）、范本自身是链接时拒用、悬空 junction 的冷安装仍可写、部分连接失败也要巡检凭据、非映射入参拒写、陈旧连接失败不跨轮（含 auto_router connect-agents 的退出码）、落盘前往返校验（tuple 作键必须拒写而非写死后续）、坏覆盖层与缺 PyYAML 都要在动手前中止、技能根类错误按前缀判定（不与含该字样的 YAML 语法错误碰撞）、漂移时写入提示三处同口径（set_value / save_config / 向导都指向「恢复真源」而不是「移走或换普通文件」）、深路径（>64 段）顶层自环同样算漂移、缺 PyYAML 时漂移修复后同进程必须清除技能根错误、逐用例还原被 rebind 改写的路径常量（单独调用也不许泄漏）、守卫顺序与 load_config 同序（技能根判定必须早于文件级链接/硬链接）、覆盖层不可信原因每次读取只探一次（两次之间状态恢复会放行）、技能根类错误不得加前缀（否则分类失效、清除算错分支）、链接类不可用要用链接处置提示（目录 junction 下「移走文件」解不开）、用例必须清理自环 junction 与还原基线（否则 %TEMP% 持续积垃圾）、`--help` 零副作用（含子命令后接 `--help`）、逐用例还原测试桩（重排/重跑不踩桩）（含四条 CLI 的 main() 级判据）
│   ├── _test_router_routes.py # 回归：路由判据（52 成员全可解析 / 命中 + 不许误伤 + 档位 + 中英混排直连 + 否决与救命合并判定 + 礼貌前缀否定 + 示例后顾 + 口语评审命中 + 否定语境不派活 / 裸 debug 不抢排障名额 / 技能对象判定（前置无别的活） / 英文能力描述不算第二件事 / 技能检索意图不派领域成员 + 创造报错 UI 不归排障 + 复合句另有活仍派领域成员（含顺手/then/问候语子句切分/否定语境不派成员/微任务复合句升档/子句切分逐字断言（含并列能力定语不切分 / 英文动词切分）/否定后仍派目标成员双向断言/大写连接词切分/救命词落在否决片段内不算救命） + 英文找技能语序 + 审兜底不归排障 + worktree·写函数不拉设计门禁 + 成员领域词自检 / Fast-Path 取最长命中 / 顺手附带的第二句仍要保住主句成员 / 能力描述子句不算另一件活 / 不必再·无需再的否定短语 / 合并·归并不被「并」切开 / 英文逗号并列 / 弄·搞·来一个算找技能 / 技能清单不归造技能 / ponytail 的不再·不想 / 诊断技能的没反应·用不了 / 英文第二件事动词补 resolve 一类 / 「我想问」类 filler / 副词「再」前的切分粒度 / YAML 故障不污染 stdout（缺 pyyaml·基础层坏·覆盖层坏三条路） / 停用流不占 limit 名额（队头阻塞） / 英文能力描述与第二件事动词表必须逐词同步 / ppt-skill 的英文找技能语序 / ponytail 的「不愿」只认紧跟动作 / 「我想问」类 filler 与请求前缀同步 / 「不打算」多字否定前缀的切分粒度 / spool_replay 防重入 / 落库失败提示走 stderr / 账本写隔离目录 / 英文能力链不跨逗号 / 否定式找技能不派 find-skills / 英文找技能三语序只写在成员词表 / ppt 是搜索目标才否决 / 英文能力链含 make·build / 否定前置剥段后实干子句不被吞 / 技能子句不算另一件活 / 否掉工具不等于否掉找技能 / 勿再找技能不落空流水线 / 造技能句里另有真活仍派领域成员 / 安全提问优先于通用评审）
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
│   └── SKILL.md            # 新技能骨架模板（参考用；纳管前必须自己补齐 SKILL.md，门禁不代生成）
├── references/
    ├── capability-map.md   # 50 大成员能力全景映射表与冲突优先级
    └── AOCI认知索引升级架构计划.md # 待实施：规模触发、治理闭环与分阶段验收
└── assets/
    └── cover.svg           # README 概念图（纯矢量，随源码一起版本化）
```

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

# 部署形态：链接（推荐，七根共用一份快照）或副本
python scripts/wizard_setup.py --link --mode link
python scripts/wizard_setup.py --unlink          # 退回独立副本
```

> **为什么需要 `--deploy`**：首次向导只执行一次，仓库之后的每次提交都不会自动分发。
> 实测过一次：多个 Agent 根（Codex / Claude Code / DSH / Cursor / Gemini CLI 等）
> 的副本全部落后一个功能，每个 agent 都在跑旧代码，而没有任何提示。
>
> `--deploy` 的退出码等于「四类失败全空」：巡检 stale/leaked/broken、链接修复错误、
> 副本分发错误、快照不完整。任一类非空就 exit 1，且**不再打印 `[OK]`**（旧实现会先打
> `[OK]` 再 exit 1，容易被只看最后一行的人当成成功）。
>
> `--check-deploy` 对「快照里多出真源已删的文件」「快照里 `.evolution` 不可达」同样判
> `stale`：两边都全才算一致，只看「真源有的快照有没有」会漏掉这两类。
>
> 用 `--link` 可改成链接形态：七个根共用一份快照，不会再出现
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

> **私有库里有两个可读入口**（都在私有库根目录，不放 `memory/`——`sync.enabled` 默认关闭时
> `memory/` 被排除出提交，放里面等于同步不出去）：`.evolution/PROJECT.md`（这个项目是什么、有哪些能力）与
> `.evolution/TIMELINE.md`（按日期的工作主线：当天做了什么 + 当日路由派发/操作流水条数）。
> 用 `python scripts/private_repo.py project|timeline` 重建；`status` 看它在哪、配没配远端。
>
> **私有库是可选能力**：首次使用且未配置时只在 stderr 提醒一次（同机同一天一次，不影响 `route` 的 JSON）。
> 同意则由 agent 自动建：`python scripts/wizard_setup.py --init-private-repo`（先看计划加 `--dry-run`）；
> 不同意什么都不做，除跨端记忆/时间线外的功能照常。`init` 没有 `--yes` 绝不建，失败如实报错；
> 返回体带 `pushed`/`error`——**仓库建好不等于数据已上云**，推送失败会如实暴露而不是报成功。

### 两个方向

```bash
# 私有库 → 本机（换机器 / 别端推了新技能 / 回收配置）
python scripts/auto_router.py pull-private

# 本机 → 私有库（默认方向；装完技能、改完配置后留档）
python scripts/auto_router.py sync-private -m "feat: 新增某技能"
```

`--pull` 用 `git pull --rebase --autostash`，本地有未提交改动时也照样能拉，
多端同步不必先手工 stash。

### 操作日志：拉取 / 下载 / 卸载 / 上传 / 记忆都有记录

落盘位置 **`.evolution/journal/ops-<主机名>.jsonl`**（一行一条 JSON，追加写）：

| 事件 | 谁写 | 记了什么 |
|---|---|---|
| `repo.pull` | `sync_evolution.py --pull` | 前后 commit、涉及文件数、失败原因 |
| `repo.push` | `sync_evolution.py`（每次同步） | commit sha、改动文件数、是否真的推上去了 |
| `skill.download` | `tool_onboarder.py` / `obsidian_bridge.py` | 技能名、来源路径、装到哪、是否覆盖 |
| `skill.remove` | `tool_onboarder.py --remove` | 技能名、删掉的目录与文件数 |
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
python scripts/project_registry.py find my-app        # 模糊检索（别名都能命中）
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
`scripts/agent_memory.py` 把记忆放进私有层 `.evolution/memory/`（私有库 `skills-private`），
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
- **跨端同步默认关闭**：开关是 `.evolution/memory/config.yaml` 的 `sync.enabled`。它随私有库
  同步，属**全局开关**——克隆本库的新机器一落地就是库里记的值（开启后为 `true`）。关闭时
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

以一次实际使用为例：私有库跟踪了 134 个记忆文件 —— 77 篇日记、48 个项目文件
（`KEY.md` / `MEMORY.md` / `KEY-archive.md`）、全局记忆与用户档案各含归档轨、共享 `AGENTS.md`；
连续两次同步第二次零提交（幂等）；新建一条项目 `KEY.md` 后一次同步即上云、HEAD 与 origin 齐平。

---

## 📜 许可证 (License)

本项目基于 [MIT License](LICENSE) 开源发布。内部收拢的成员技能遵循其各自原始开源协议。
