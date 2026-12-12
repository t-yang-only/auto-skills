---
name: auto-skills
description: "Next-Gen AI Development Workflow Orchestrator, Multi-Skill Router & Multi-Agent Coordination Hub (v3.0 Flagship). 深度融合多 Agent 原子任务认领与排他工作台账中枢 (nm-skills 牛马协同中枢)：任务独占锁 (claim)、租约排他锁 (TTL Lease)、 严格单调防撞编号、实时任务看板 (board) 与工作日志自动归档，根除多 Agent 并发抢跑同一任务、序号同号冲突与文件覆盖痛点。 自洽收拢 50 个顶流通用工作流技能，打通 SDLC 全生命周期：前置自愈 -> 系统认知 -> 需求施压 -> 设计门禁 -> TDD/YAGNI 实施 -> 根因调试 -> 5 轴代码严审 -> 安全防线 -> 端到端验证 -> 交付收尾与记忆归档； 含技能多根寻址、Fast-Path 三档路由、MySQL/SQLite 全链路落库、多渠道通知与本地知识库（多库注册 + 检索）。完整成员清单见正文第 1 节。 当用户提到 auto-skills、nm-skills、牛马skills、工作登记、任务认领、排他锁、agent_word、多Agent协作、防止重复做任务时使用。"
metadata:
  short-description: 全能旗舰级 AI 研发全生命周期与多 Agent 协同排他台账总控中枢 (v3.0 深度融合 nm-skills)
---

# auto-skills · 全能旗舰级 AI 研发与多 Agent 协同中枢 (v3.0)

`auto-skills` 是面向复杂软件工程、AI 自治研发与多 Agent 协同的 **端到端工作流调度、排他防撞与技能编排总控引擎**。

它深度融合了 **多 Agent 牛马协同台账 (nm-skills v2.0)**，自洽收拢了 **50 个顶流高星通用 Agent Skills**，不仅打通了从「前置自愈 -> 系统认知 -> 需求施压 -> 设计门禁 -> TDD/YAGNI实施 -> 根因调试 -> 5轴代码严审 -> 安全防线 -> 自动化测试 -> 交付收尾与记忆归档」的完整工业级生命周期闭环，更彻底解决了**多 Agent 在同一工程下并发作业时抢跑同一任务、编号同号冲突与代码互撞覆盖**的行业顽疾！

---

## 1. 核心架构 (Unified Architecture)

母 Skill 内部 100% 自洽收拢（Bundles 50 top-tier universal workflow skills，零缺失多根回退解析）：

```text
auto-skills/
├── SKILL.md                # 全局调度规范、多 Agent 协同契约与生命周期规则
├── README.md               # 开源项目全景说明文档
├── aoci.txt                # AOCI-CODE 认知根声明 (CognitionSet 注册与卷拓扑)
├── aoci.meta.txt           # AOCI-CODE 元数据卷 (标签字典与 FRAS 规范约束)
├── aoci.code.txt           # AOCI-CODE 代码认知卷 (FRAS 仓库认知地图)
├── LICENSE                 # MIT 开源协议
├── .gitignore              # Git 过滤规则 (包含 .evolution 私有进化区保护)
├── .gitattributes          # 统一行尾为 LF (防 Windows autocrlf 把检出改成 CRLF)
├── requirements.txt      # Python 运行时依赖 (PyYAML / pymysql / cryptography)
├── config/                 # 统一配置中心 (默认下载时配置细节为空)
│   ├── config.yaml         # 活跃配置文件 (默认空配置模版)
│   ├── config.example.yaml # 完整配置注释范例文本
│   └── db.password.example # 数据库密码文件范本 (复制为 db.password 并填真值)
├── scripts/
│   ├── skill_catalog.py    # 路由与项目说明共用的内置成员、私有扩展和多根寻址
│   ├── auto_router.py      # v3.0 智能多根自适应寻址、任务分级、协同命令与引导分发器
│   ├── db_sync.py          # 数据库存储与全链路自动落库引擎 (MySQL 8.4 专有子账户支持)
│   ├── experience_mining.py# 历史工具链调用与经验挖掘沉淀引擎 (30天滚动清理)
│   ├── config_manager.py   # 统一全局配置读写与多层自适应合并引擎
│   ├── wizard_setup.py     # 首次调用配置向导与跨 Agent 自动连接引擎
│   ├── pull_persona_traits.py # 从知识库自适应拉取女友人格定义与温情特性
│   ├── nm_register.py      # 原生内置：多 Agent 原子任务认领、排他租约锁与台账维护
│   ├── sync_evolution.py   # 用户个人私有 Git 仓库一键同步与推送引擎（--pull 拉取 / 默认推送）
│   ├── private_repo.py     # 私有库可选能力：PROJECT.md（项目是什么）+ TIMELINE.md（哪一天做了什么）+ 首次使用提醒与「同意才建」
│   ├── _test_private_repo.py  # 回归：私有库（项目说明/时间线倒序/提醒限频且只走 stderr/未同意不建）
│   ├── runtime_io.py       # 操作日志与技能统计的公共字段、JSONL 追加及落库错误记录
│   ├── op_journal.py       # 操作日志：私有库拉取、技能下载、技能卸载、上传私有库、记忆五类动作的追加记录与查询
│   ├── skill_usage.py      # 内部子技能调用统计：每次路由派发了哪几个成员、各被派发多少次（--days/--json/--top），落 .evolution/stats/；每记一次即自动推送私有库（sync_evolution.auto_sync_private_evolution，后台执行不阻塞调用）
│   ├── agent_memory.py     # 跨 agent 私有记忆层：五轨（user/memory/key/project/daily）读写 + 分层注入 + 分支过滤 + 归档/删除 + 导入导出
│   ├── project_registry.py # 跨 Agent 项目登记库：每次调用自动登记（模糊名/核心要点/阶段/机器指纹/推送回执），换 Agent 或换机器可接手
│   ├── notify_push.py      # 多渠道消息同步中心 (支持 Server酱/企微/飞书/钉钉等8大渠道)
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
│   ├── _test_untrusted_text.py # 回归：34 项（命中真实注入样本 / 不误报正常技术文本 / 变异检查）
│   ├── _test_conn_reuse.py  # 回归：连接复用守卫（复用确发生 / 池不泄漏 / doctor 绕过池 / 变异检查）
│   ├── _test_mutex_guards.py # 回归：FileMutex 互斥守卫（活着的持有者不被抢 / 释放不误删他人锁 / 变异检查）
│   ├── _test_r12_hardening.py # 回归：协调锁回收/释放守卫重试·含 # 任务 ID·非法过期时间与 TTL·结构化凭据脱敏（157 项）
│   ├── _test_concurrent_claim.py # 回归：真实并发互斥（8 进程同时认领：同任务恰好 1 个成功 / 不同任务编号两两不同）
│   ├── _test_cli_smoke.py   # 回归：nm_register 全部子命令冒烟（不抛裸栈 / 退出码可判别 / check-file 两分支）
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
│   ├── _test_router_routes.py # 回归：路由判据（52 成员全可解析 / 真实口吻必须命中 / 不许误伤 / 档位判定 / 中英混排直连 / 否决与救命合并判定 / 礼貌前缀否定 / 示例后顾 / 口语评审命中 / 否定语境不派活 / 裸 debug 不抢排障名额 / 技能对象判定（前置无别的活） / 英文能力描述不算第二件事 / 技能检索意图不派领域成员 / 创造报错 UI 不归排障 / 复合句另有活仍派领域成员（含顺手/then/问候语子句切分/否定语境不派成员/微任务复合句升档/子句切分逐字断言（含并列能力定语不切分 / 英文动词切分）/否定后仍派目标成员双向断言/大写连接词切分/救命词落在否决片段内不算救命 / 救命词必须落在**所有**否决片段之外 / TDD 通用否定前缀 / ponytail 距离与豁免的词界 / 句首礼貌语词界 / 被抢成员必须赢过泛成员 / 指名 skillnet 与发起评审的并发否决） / 英文找技能语序 / 审兜底不归排障 / worktree·写函数不拉设计门禁 / 成员领域词自检 / Fast-Path 取最长命中 / 顺手附带的第二句仍要保住主句成员 / 能力描述子句不算另一件活 / 不必再·无需再的否定短语 / 合并·归并不被「并」切开 / 英文逗号并列 / 弄·搞·来一个算找技能 / 技能清单不归造技能 / ponytail 的不再·不想 / 诊断技能的没反应·用不了 / 英文第二件事动词补 resolve 一类 / 「我想问」类 filler / 副词「再」前的切分粒度 / YAML 故障不污染 stdout（缺 pyyaml·基础层坏·覆盖层坏三条路） / 停用流不占 limit 名额（队头阻塞） / 英文能力描述与第二件事动词表必须逐词同步 / ppt-skill 的英文找技能语序 / ponytail 的「不愿」只认紧跟动作 / 「我想问」类 filler 与请求前缀同步 / 「不打算」多字否定前缀的切分粒度 / spool_replay 防重入 / 落库失败提示走 stderr / 账本写隔离目录 / 英文能力链不跨逗号 / 否定式找技能不派 find-skills / 英文找技能三语序只写在成员词表 / ppt 是搜索目标才否决 / 英文能力链含 make·build / 否定前置剥段后实干子句不被吞 / 技能子句不算另一件活 / 否掉工具不等于否掉找技能 / 勿再找技能不落空流水线 / 造技能句里另有真活仍派领域成员 / 安全提问优先于通用评审）
│   ├── _test_knowledge_base.py # 回归：知识库注册表（增删切换 / 检索命中 / 路径校验 / 单库迁移）
│   └── _test_hk_link_live.py # 本地节点链路自检单测（mock pm2 与 gateway）
├── tools/                  # 内部完全自洽收拢的 50 大核心通用工具集
│   ├── using-superpowers/  # 【流程基座】动手前技能全盘扫描（绝对第0步）
│   ├── skills-manager-cli/ # 【环境管理】驱动 skm 完成跨环境软链接修复与纳管
│   ├── codex-memory-guard/ # 【记忆守护】跨轮任务边界防护与关键记忆写入守卫
│   ├── nm-skills/          # 【协同防撞】多 Agent 原子任务排他认领、防同号冲突与工作台账 (v2.1)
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

## 2. 深度融合：多 Agent 原子任务认领与排他工作台账 (nm-skills)

在同一工程目录下，当多个 Agent（Codex、Cursor、DSH、Claude、WorkBuddy、豆包）并行协作时，**必须执行原子排他认领**：

### 核心机制：
1. **排他租约锁 (Lease with TTL)**：基于底层原子排他锁，任何 Agent 在开始修改代码前必须成功 `claim`。若已被其他活跃 Agent 认领，立即硬性拦截并报告持有者及剩余租约，**彻底防止两个 Agent 同时进行同一任务**；
2. **严格单调单向编号**：分配 Agent 编号 (`NM-<CLIENT>-XXX`) 时使用互斥锁保护，彻底根除编号重复冲突；
3. **文件防撞预警**：认领时声明涉及的文件；若检测到其他进行中任务正在修改重叠文件，立即预警拦截；
4. **统一台账看板**：自动在工程根目录维护 `agent_word/`，包含 `任务认领表.md`（实时看板）、`工作登记表.md`（流水总表）、`工作日志.md`（详细复盘日志）等。
5. **技能多根寻址（固定根 + 动态发现）**：解析成员技能时先查固定根（自带 `tools/` → 私有进化区 → 同级母技能 → 常见 harness 根），再查**动态发现**的根 —— 扫描 `~/*/skills` 与 `~/*/skills` 中确实含 `SKILL.md` 的目录，按路径排序、规范化去重后缓存。这样用户在任意 harness（Claude Code / Cursor / Gemini / Hermes / CodeBuddy / zcode / OpenClaw …）里装的技能都能被解析到；只靠硬编码列表时，实测 20+ 个技能根里有 17 个是盲区，「零遗漏」会变成空话。

### 常用原生命令：
```bash
# 1. 任务认领 (动手前必做：成功加锁并分配严格递增编号；被抢占则强行拦截)
python scripts/auto_router.py claim --task-id "TASK-AUTH-01" --task "重构系统认证逻辑" --client CODE --files "auth.py"

# 2. 查看看板 (查看当前谁在执行什么任务、租约有效期)
python scripts/auto_router.py board

# 3. 文件冲突前置检测 (检查文件是否被其他活跃 Agent 锁定占用)
python scripts/auto_router.py check-file --files "auth.py,router.py"

# 4. 长任务租约续期 (为当前正在进行的任务延长租约时长)
python scripts/auto_router.py renew --task-id "TASK-AUTH-01" --extend 60

# 5. 查看身份与锁状态感知
python scripts/auto_router.py whoami

# 6. 任务完成 (释放排他锁，追加详细工作日志与技能建议)
python scripts/auto_router.py done --task-id "TASK-AUTH-01" --changes "已完成认证模块重构" --files "auth.py"

# 7. 放弃/转交任务
python scripts/auto_router.py release --task-id "TASK-AUTH-01" --reason "等待前置PR合入"

# 8. 清理超时僵尸锁
python scripts/auto_router.py gc

# 9. 查看最近工作登记流水
python scripts/auto_router.py log --limit 15
```

---

## 3. 全局配置中心与首次 Agent 启动引导 (Config & Wizard)

在 `config/` 目录下提供全局配置能力（首次下载时所有细节配置项均为空）：
- **配置文件**：`config/config.yaml`（活跃配置模板）与 `config/config.example.yaml`（注释范本）；
- **首次运行第 0 步（装运行时依赖）**：`python -m pip install -r requirements.txt`。依赖是**按解释器**生效的（不是按项目）——用哪个 Python 跑脚本就得给那个 Python 装一份，裸 `pip` 常命中另一个解释器，表现为「装过了仍报缺依赖」；
- **首次强制引导门禁**：任何 AI Agent 首次调用 `auto-skills` 无论执行什么任务，系统都会优先辅助用户完成基础配置：
  1. 是否自动检查并下载公开 `auto-skills` 更新；
  2. 是否永远默认启用 `nm-skills` 在项目目录下建立执行登记（`agent_word/`）；
  3. 多渠道推送凭据（Server酱、企业微信、飞书、钉钉等）；
  4. 是否默认启用女朋友人格模式，以及是否从本地/在线知识库拉取人格温情特性；
  5. 是否建立并同步到个人私有 Git 进化仓库（`<your-private-vault-repo>`）；
- **跨 Agent 自动连接与镜像**：配置完成后自动扫描本机所有 Agent 技能目录（Codex, Agents, DSH, WorkBuddy, Claude Code, Cursor 等），一键建立互联同步。

```bash
# 启动配置向导
python scripts/auto_router.py setup

# 扫描并连接本机所有 Agent 环境
python scripts/auto_router.py connect-agents

# 查看当前配置与 Agent 互联状态
python scripts/wizard_setup.py --status
```

---

## 4. SDLC 全生命周期阶段感知流水线

调度引擎会根据任务意图自动挂载对应生命周期阶段：

1. `pre-flight` (前置侦测) -> `using-superpowers`：全盘扫描适用技能，声明行动前提。
2. `manage` (环境与协同) -> `skills-manager-cli` / `codex-memory-guard` / `nm-skills`：软链修复、记忆防跨轮遗忘、多 Agent 任务排他认领与工作台账。
3. `acquire` (能力供应链) -> `find-skills` / `skill-discovery` / `skillnet`：自动检索、深度评估或从代码逆向沉淀技能。
4. `understand` (系统侦查) -> `codebase-onboarding`：生成架构拓扑与上手指南。
5. `clarify` (极限施压) -> `grill-me`：苏格拉底式反向质询，深挖需求边界漏洞。
6. `design` (方案门禁) -> `brainstorming` / `markdown-viewer`：**硬性门禁**，设计未获批准严禁写代码。
7. `implement` (TDD极简实施) -> `test-driven-development` / `ponytail` / `cli-creator` / `jupyter`：红绿测试驱动开发，YAGNI 极简编码。
8. `verify` (根因排错与安全严审) -> `systematic-debugging` / `code-review` / `verification-before-completion` / `receiving-code-review` / `diagnosing-skills` / `security` / `authorized-pentest-guard` / `playwright` / `ci`：4步根因调试、5轴严审、漏洞加固与端到端 UI 测试。
9. `handoff` (交付收尾与归档) -> `closeout` / `team-handoff` / `memory-consolidate`：交付核验与记忆整理。

---

## 5. 极速模式 (Fast-Path) 与 Token 优化

为防止微小任务或查询类任务浪费 Token，`auto-skills` 搭载了三档自适应路由：
- `--mode auto` (默认)：智能判定任务复杂度。小任务自动走 Fast-Path（仅调用 1 个最关键技能），大任务拉起完整 SDLC；
- `--mode fast`：强制极速单点执行，节省 90%+ 上下文 Token；
- `--mode full`：强制拉起全套工业级流程。

```bash
# 极速排错示例
python scripts/auto_router.py --mode fast "修复 auth.py 中的 SyntaxError"
```

---

## 6. 数据库存储、工具链自动落库与经验挖掘 (MySQL 8.4)

> **默认开启**：`database.enabled: true`。多 Agent 台账 / 审计留痕 / 经验挖掘开箱即用。
> 想彻底不发数据时，在 `.evolution/config.yaml` 把 `database.enabled` 改成 `false`，
> 或只关掉不需要的 `streams` 分项。
>
> **回归不污染生产库**：测试脚本通过 `_test_isolation.py` 设置 `AUTO_SKILLS_DB_ISOLATE`，
> 把落库重定向到进程内的临时 SQLite（暂存与熔断状态一并隔离），进程结束即失效，
> 不改任何配置文件——因此不存在「测试崩了把生产落库静默关掉」的残留风险。
> 隔离库**自身有端到端自证**（`python scripts/_test_isolation.py`）：六条流各写一行、
> upsert 幂等、零死信，全部从隔离库里读回来判定。这一条不是装饰——2026-11-12 之前
> sqlite 分支因占位符/方言/无 commit 三重原因一行都写不进，而"隔离已配好"看起来一切正常。

需要落库时支持 MySQL 8.4 云端/内网数据库与 SQLite 本地双模：
- **专用权限最小化子账户**：日常工具链落库采用只具备 `SELECT, INSERT, UPDATE, DELETE` 权限的专用子账户（如 `auto_agent`），彻底杜绝 DROP/ALTER 等高危系统权限污染；
- **全链路自动落库**（仅 `database.enabled: true` 时）：任务认领 (`nm_tasks`)、工作完成与日志 (`nm_work_logs`)、工具链调用轨迹 (`tool_execution_traces`)、技能资产台账 (`skill_registry`)、路由器审计 (`router_audit_logs`)、参考文献定义 (`academic_references`) 全部无感自动写入。工具链轨迹的**自动触发点**（诚实边界：能自动拦的是本 Skill 自己的执行链，"任意 harness 里每一次 Read/Bash 调用"需要 harness 级钩子，不在本 Skill 能力内）：
  - `auto_router.py <任意查询>` -> `route_dispatch` 轨迹（stage=pre-flight，含 tier 与流水线摘要）
  - `nm_register.py claim` / `done` -> `claim` / `done` 轨迹（stage=coordination）
  - 其余工具调用显式记录：`auto_router.py trace <工具名> "<做了什么>" [--action] [--stage] [--status FAILED --error "..."] [--duration-ms N]`
  - Python 内用 `db_sync.trace_tool(...)` 上下文管理器（自动测耗时、自动判成败）；
  - **落库失败绝不静默**：统一写 `.evolution/db_sync_errors.log`（此前是 `except: pass`，"没报错"会被误当成"在写"）；
- **30天滚动清理**：工具调用轨迹自动滚动清理超过 30 天的历史记录，保持数据库轻量高响应；
- **历史经验挖掘**：遇到相似工程报错或多 Agent 协作冲突时，自动通过 `scripts/experience_mining.py` 挖掘过往成功避坑经验。

```bash
# 查看数据库状态与统计
python scripts/auto_router.py db --status

# 针对相似问题检索过往工具链执行经验
python scripts/auto_router.py exp "多 Agent 任务冲突"

# 查看最近 30 天工具调用排行榜与成功率
python scripts/auto_router.py exp --top-tools
```

---

## 7. 多渠道消息同步与 Obsidian 在线知识库

- **多渠道消息聚合广播** (`scripts/notify_push.py`)：支持配置 Server酱 Turbo (微信)、企业微信、飞书、钉钉 (带签名)、PushPlus、Telegram、Bark、自定义 Webhook，任务完成或 Git 提交时并行广播；
- **Obsidian 本地/在线知识库双模桥梁** (`scripts/obsidian_bridge.py`)：支持配置在线端点与访问密钥（均可留空），首次运行自动探测本地/在线环境并决定最优同步方式；
- **本地知识库注册表与检索** (`scripts/knowledge_base.py`)：可定义多个本地知识库（Obsidian vault / markdown 目录 / llm-wiki），按关键词检索并给出 `文件:行号`；
- **双轨私有进化区** (`.evolution/`)：独立 Git 仓库保护个人偏好与敏感凭据，上游主库更新时零覆盖、零污染。

### 7.1 完成任务后必须主动通知（不要等人来问）

**这是硬规则，不是可选项。** 上一节描述的只是「工具具备广播能力」——
工具不会自己触发。实测确认：`auto_router.py` 与 `nm_register.py` 里
**没有任何通知调用**，也就是说**不显式执行通知命令，人不会收到任何消息**。
人不在你的对话现场，不通知等于没交付。

```bash
# 中大型任务 / 长时任务完成时，收尾必须跑这一条
python scripts/notify_push.py \
  -t "任务完成：<一句话说清做了什么>" \
  -d "**结论**：…\n**改动**：…\n**验证**：…\n**遗留**：…" \
  --project "<项目名>" --tags "任务完成"
```

如果本次改动包含提交推送，用这条一次做完（它提交、推送、再发通知）：

```bash
python scripts/git_push_notify.py -m "feat: …" --project "<项目名>"
```

**何时该通知 / 何时不该**（防止刷屏，也防止漏报）：
- 该通知：中大型实现、重构、排障结束；长时任务（>10 分钟）跑完；
  需要人拍板或知情的结论；任务失败且短期无法自解决。
- 不必通知：纯问答、单行小修、纯查询——这类没有「交付物」可言。
- 判断标准就是一句话：**人需不需要在对话之外知道这件事**。

**唯一会自动发出的通知**是落库熔断（`db_sync._notify` 在连续失败触发
熔断时报警）——那是故障告警，不能当作「任务完成回执」。

发送前先确认通道可用（只读，不会打扰人）：

```bash
python scripts/notify_push.py --config-list   # 看哪个渠道启用、凭据是否为空
```

### 7.2 通知方式与「要不要通知」都在配置文件里选

**不要为了改通知行为去动代码** —— 这两项是配置项，写在
`.evolution/config.yaml`（覆盖层，不进公开库）的 `notifications` 段：

```yaml
notifications:
  enabled: false           # 只写 false 才静默；null / true / 不写 = 照常通知
  channels: [serverchan]   # 只通知这些渠道；留空 = 用各渠道自己的 enabled
```

三个容易踩的点：

1. **`enabled` 的语义是「显式写 false 才静默」，不是「必须显式 true 才发」。**
   这个键**此前从来没被任何代码读过**（全库只有 `db_sync` 的熔断告警读
   `notifications` 段），`notify_push.py` 根本不看它 —— 也就是
   「在配置里选是否通知」曾经写什么都不生效。若改成"默认关"，老配置
   升级后会**突然一条通知都收不到、且毫无报错**，所以这里刻意取
   「缺省即放行」。
2. **`channels` 支持列表与逗号串两种写法**：`[serverchan, feishu]` 或
   `"serverchan,feishu"`。
3. **命令行 `--channel X` 永远优先于配置** —— 一次性覆盖用命令行，
   长期策略写配置。

> 各渠道的**凭据与启用状态**是另一处：`.evolution/secrets/notify_channels.json`
> （私有层，见 7.3）。配置里的 `channels` 只是"从已启用的里再筛一层"。

### 7.3 凭据一律只放私有层 `.evolution/secrets/`

`db.password`、`notify_channels.json`
**只存 `.evolution/secrets/` 一处**，随私人库做多端同步；各 Agent 根的
`config/` 下**不得**再出现凭据副本或硬链接（那些根经 `snapshot → 真源`
的 junction 读同一份）。

> `gateway.token` / `gateway.url` 已于 2026-11-12 删除：全库没有任何代码读取
> 它们（剩余引用只有文档与守卫）。`.gitignore` 与 `SECRET_FILES` 里仍保留这
> 两个名字，是**防复活** —— 万一旧副本回到某个根的 `config/` 下，巡检仍会清掉
> 并报 leaked。

判据由 `scripts/_test_deploy_guards.py` 守着，方向是双向的：
*没有任何根留存旧路径凭据* + *每个根都能经私有层读到凭据*。
只测前一条会在"凭据彻底丢了"时照样绿。

### 7.4 人看的与 AI 看的要分开（通知只放结论）

这条不是风格偏好，是**可用性契约**：通知是给人看的，而人只会在手机上扫一眼。
混进机器细节的后果是**人干脆不读了** —— 那比不发通知还糟。

| | 给谁看 | 放什么 | 放哪 |
|---|---|---|---|
| **手机通知** | 人 | 做了什么 / 结果 / 要我做什么 | 标题 + ≤3 行正文 |
| **commit message** | AI + 桌面端 | 完整改动概要、文件清单、验证命令、判据 | `git log` |
| **落盘报告** | AI | 原始输出、逐项证据、时间线 | `.evolution/` 或项目目录 |

**通知正文里不放**：

- `git diff --stat` 之类的**等宽表格** —— 手机上读不了（原 `git_push_notify.py` 正是这么干的）
- 文件清单、验证命令原文、日志片段
- **恒真的状态行**（`执行状态：SUCCESS` —— 在"完成"模板里它零信息）
- 每条都出现的固定签名行

**判据**（机器守的，见 `_test_cli_smoke.py`）：`notify_task_complete()` 产出的正文
**≤280 字符、≤5 行**，且不含重标题 / 加粗标签 / 代码块围栏。

> 这与知识库既有的分层**同源**：那里也是「根目录只放人看的、`Agent/` 放 AI 看的」。
> 不是新造一套规矩，是把同一条原则用到通知上。

### 7.5 本地知识库：可以定义多个，并且查得出来

`obsidian_bridge.py` 管的是「导入/导出技能笔记」；**检索**归 `knowledge_base.py`。
两者共用同一个默认库路径，互不冲突。

```bash
# 看有哪些库、路径是否可用（status 会逐库报告 markdown 文件数）
python scripts/knowledge_base.py list
python scripts/knowledge_base.py status

# 定义一个本地库（Obsidian vault / 任意 markdown 目录 / llm-wiki 结构都可以）
python scripts/knowledge_base.py add main "<你的知识库目录>"
python scripts/knowledge_base.py add notes "<另一个目录>" --type markdown --desc "读书笔记"

# 切换默认库 / 移除（移除只从注册表里摘掉，磁盘文件一个不动）
python scripts/knowledge_base.py use notes
python scripts/knowledge_base.py remove notes

# 检索：字面关键词、不区分大小写，命中给 文件:行号
python scripts/knowledge_base.py search "关键词"
python scripts/knowledge_base.py search "关键词" --kb notes --limit 30
python scripts/knowledge_base.py files --kb notes
```

三条要知道的：

1. **库定义存在 `.evolution/knowledge_bases.json`**（私有层，且已被 `.gitignore`
   排除）——记录的是本机磁盘路径，跨端同步只会互相覆盖。
2. **老安装不用重配**：首次运行时会把 `obsidian_bridge` 已配好的 `vault_path`
   自动收编为默认库 `main`。
3. **路径不存在会被直接拒绝**（add 时非零退出）。这是刻意的：静默接受一个坏
   路径，后果是检索永远返回 0 条，使用者会读成「知识库里没有」而不是「路径配
   错了」——本项目反复踩过「配置写了不生效却不报错」这一类。

检索默认跳过 `.git` / `.obsidian` / `node_modules` 等目录：那些不是知识内容，
扫进去只会让检索变慢、把噪声混进结果。


---

## 8. 私有库双向同步与操作日志 (Private Sync & Op Journal)

### 8.1 两个方向，别只记住一个

| 命令 | 方向 | 什么时候跑 |
|---|---|---|
| `python scripts/auto_router.py pull-private` | 私有库 → 本机 | 换机器、别端推了新技能、想回收配置 |
| `python scripts/auto_router.py sync-private` | 本机 → 私有库 | 装完技能、改完配置、想留档 |

等价的直呼写法：`python scripts/sync_evolution.py --pull` 与 `python scripts/sync_evolution.py -m "..."`。

`--pull` 用的是 `git pull --rebase --autostash`：本地有未提交改动时不会因为「工作区不干净」被拒绝，
多端同步才可能无人值守。原来只有推送方向，等于「技能只出不进」，另一台机器装的东西本机永远看不到。

### 8.1.1 私有库里有两个「人一眼能看懂」的入口

私有库不只是备份：它同时回答两个问题——**这是什么项目**、**哪一天做了什么工作**。

| 文件 | 回答什么 | 谁生成 |
|---|---|---|
| `.evolution/PROJECT.md` | 项目是什么、解决什么问题、有哪些能力（按类列成员）、目录入口 | `python scripts/private_repo.py project`（自动，可重跑） |
| `.evolution/TIMELINE.md` | 按日期倒序的**工作主线**：当天的工作条目 + 当日路由派发/操作流水条数 | `python scripts/private_repo.py timeline`（自动，可重跑） |

`TIMELINE.md` 的**日期取三条来源的并集**：`daily/<YYYY-MM-DD>.md` + `journal/ops-*.jsonl`（全主机）
+ `stats/skill-usage-*.jsonl`（全主机）——只按 daily 枚举会漏掉「当天只跑了活、没写日志」的日子，
而那种日子恰恰最需要能被回看。每天的内容按 `§` 切条目（不是取文件前几行，那样一天有 9 条只会显示 5 条），
明细小节只展开最近 10 天、更早的日期留在表格里（日期 + 首条 + 条数 + 当日路由派发次数），规则写在表头。
`不要手改**（下次生成会覆盖）；要补一天的内容用 `agent_memory.py append daily --text "..."`。

```bash
python scripts/private_repo.py status      # 私有库在哪、配没配远端、两个入口在不在、根目录是否安全
python scripts/private_repo.py project     # 重建 PROJECT.md
python scripts/private_repo.py timeline    # 重建 TIMELINE.md
```

### 8.1.2 私有库是**可选**能力：提醒 → 同意 → 自动建立

第一次用本 skill、且没配私有库时，会在 **stderr** 打一行提醒（同一台机器同一天只提醒一次，
不污染 `route` 的 JSON 输出），说明它记录什么、以及两条路：

```bash
# ① 同意：由 agent 自动建一个私有仓库（需要已装 gh 且 gh auth login 过）
python scripts/wizard_setup.py --init-private-repo
#    等价于 private_repo.py init --yes；先看它将做什么：加 --dry-run
python scripts/private_repo.py init --dry-run

# ② 不同意：什么都不做。除「跨端记忆/时间线」外的功能照常，提醒当天不再重复。
```

`init` 的三条硬边界：没有 `--yes` 就**不建**；`--dry-run` 只打印计划、不碰磁盘不联网；
建失败如实报错（缺 gh / 未登录 / 网络失败），**绝不伪造「已建立」**。已有私有库的机器用
`sync_evolution.py --set-remote <url>` 指过去即可，不需要重建。

**推送结果单独回报**：`init` 的返回体里有 `created` / `committed` / `pushed`（布尔）与 `error`（失败时是 git 的原始错误前 300 字）。
仓库建好 ≠ 数据已上云——远端凭据过期、网络失败时 `created` 仍可为真而 `pushed` 为假，
调用方必须看 `pushed`：CLI 在 `created && !pushed` 时**退出码非零**，`wizard_setup --init-private-repo`
会打 stderr 并返回 1。判据见 `_test_private_repo.py` 的「推送回报」与「CLI：created 但未推送 → 退出码非 0」。

**建库顺序是硬约束**：`_ensure_gitignore` → `git init -b main` → 写 `PROJECT.md`/`TIMELINE.md`
→ `git add`/`git commit` → **再** `gh repo create --source . --remote origin` → 最后 push。顺序反了会在 0 提交的空仓上
`gh repo create --push`，实测必失败（`--push enabled but no commits found`），「同意后自动建立」整条路直接堵死。
`init` 还会给私有库补一份自己的 `.gitignore`（新机器上没人替它写），忽略运行期状态。**清单只有一个来源**：`sync_evolution.GITIGNORE_LINES`，`private_repo._runtime_ignore()` 直接取它、只额外加 `.private-repo-notice*` 与 `agy_review.log`——以前两边各抄一份，漏一行就会让那个运行期文件被 `git add -A` 提交进私有库（多端来回冲突，还暴露本机活动痕迹）。另外 `.gitignore` 被换成符号链接/硬链/junction 时**不写入**（写进去等于写层外），
且此时 `init` 直接以 `reason=gitignore-unsafe` **中止**——以前只拒绝写入、仍照常 `git add -A` 推送，
结果该被忽略的运行期状态反而被提交进私有库。

生成物写失败时也**立即中止**：`PROJECT.md` 写不出来就不再写 `TIMELINE.md`，
且旧副本（`.evolution/memory/` 下的那一份）只在写成功**之后**才清——
顺序反了的话，落点一旦被围栏拒绝，用户手里一份都不剩。

**提醒的限频状态不在私有库里**：落在本机 `%LOCALAPPDATA%\auto-skills\private-repo-notice-<host>`。
放私有库里有三个后果，都实测过：① 新机器 `git add -A` 会把它提交进去（越过私有库文件白名单）；
② 同步到他机后 A 机的日期会压住 B 机的提醒；③ 文件名不带主机名，多端必冲突。
另外**隔离环境不提醒也不写盘**（`AUTO_SKILLS_MEMORY_DIR` / `_STATS_DIR` / `_REGISTRY_DIR` / `_DB_ISOLATE` /
`_JOURNAL_DIR` 任一存在；显式给了 `AUTO_SKILLS_NOTICE_STATE` 时按指定路径写，那是给判据用的入口，空白串视为未给），
`--dry-run` 更是**一个字节都不写**。

### 8.2 操作日志：五类动作都有地方可查

日志落在 **`.evolution/journal/ops-<主机名>.jsonl`**（追加写，一行一条 JSON）。

为什么按主机名分文件：私有库是跨端同步的，同一个日志文件被多台机器同时追加会在 git 里制造冲突；
按主机名分开后，「多端历史都能查」与「单端只追加」两件事同时成立。也正因如此，
`journal/` **不在** `.evolution/.gitignore` 里（其余运行时状态仍然排除）。

```bash
python scripts/auto_router.py journal --tail 20       # 最近 20 条
python scripts/auto_router.py journal --stats         # 按事件名聚合
python scripts/auto_router.py journal --grep 私有库    # 关键字检索（含全部字段）
python scripts/auto_router.py journal --note "结论：xxx" --tags 约定,踩坑   # 记一条记忆
```

| 事件 | 何时自动写入 | 关键字段 |
|---|---|---|
| `repo.pull` | 每次 `--pull` | `ok` `before` `after` `files` `error` |
| `repo.push` | 每次私有同步（无论有无改动） | `ok` `commit` `files` `pushed` `message` |
| `skill.download` | `tool_onboarder` 收拢外部技能 / `obsidian_bridge` 从知识库导入 | `skill` `source` `path` / `imported` `failed` |
| `skill.remove` | `tool_onboarder --remove` 卸载已纳管技能 | `skill` `target` `path` `files` |
| `memory` | `journal --note` | `text` `tags` `source` |

三条纪律（都踩过才写下来的）：

1. **日志写失败不影响主流程** —— `record()` 内部吞异常并返回 `False`，调用方不必包 `try`。
   一条记录没有一次同步重要。
2. **绝不记凭据** —— 只写 commit sha、路径、条数这类结构事实。
3. **失败也要记** —— `ok=False` + `error` 比「什么都没有」有用：「今天没同步」与
   「同步失败了」事后必须能分清，这正是原先只 print 一行的问题所在。

### 8.3 项目登记库：换 Agent、换机器也能接手

`nm-skills` 的台账只回答「本机、本仓库的这个任务现在谁在做」。换一个 Agent、换一台机器时，
最先要问的却是：这个项目是干什么的、上一轮停在哪、这些事实是哪台机器跑出来的、后来推没推到
GitHub、跟哪个库。这三件事由 **`.evolution/registry/`**（随私有库上云）回答。

它挂在既有必经路径上，**不需要使用者记得登记**：

| 触发点 | 阶段 | 记了什么 |
|---|---|---|
| `auto_router.py` 每次路由判定 | `route` | 任务原话、档位、成员计划 |
| `nm_register.claim_task_atomic` | `claim` | 任务号、涉及文件、租约，**成功/被占/文件冲突三种结局都记** |
| `nm_register.complete_task_atomic` | `done` | 改动、文件、用到的 Skill/工具 |
| `nm_register.release_task_atomic` | `release` | 放弃原因 |
| `sync_evolution.py` 推送成功 | `push` | 推到了哪个 GitHub 库、哪个 commit |

```bash
python scripts/project_registry.py find 点餐            # 模糊检索（不同 Agent 的叫法都能命中）
python scripts/project_registry.py show --project .      # 打印接手摘要（profile.md）
python scripts/project_registry.py event --stage note --project . --note "迁移卡在 X"
python scripts/project_registry.py list --limit 20
python scripts/project_registry.py rebuild                # 视图被合并搞乱时从事件流重算
python scripts/project_registry.py doctor
```

四条设计取舍（每条都对应一个具体的翻车模式）：

1. **事件流是唯一事实源**：`events-<主机名>.jsonl` 只追加；`project.json` / `profile.md` /
   `index/*` 全是派生视图。多端 git 合并冲突只可能落在派生物上，`rebuild` 一次即对齐。
2. **`pid` 只由身份派生、不含项目名**：git 远端归一后取 sha1，同一个仓库在两台机器克隆
   下来会落到同一个 `pid`；把名字编进 `pid` 会让「shop-app」和「点餐系统」分裂成两个项目、
   事件流各写一半（回归 `T8`/`T10b` 专门守这条）。
3. **一机一文件**（同操作日志）：`events-<host>.jsonl`、`index/*-<host>.jsonl`。
   `.gitignore` 只排除 `.push-<host>.json`（本机推送水位）与 `.errors-<host>.log`（失败留痕）。
4. **登记失败绝不影响主流程**：钩子内部吞异常返回 `False`，`claim`/`route`/`done` 永远先
   保证自己的返回值；失败写 `.errors-<host>.log`，由 `doctor` 暴露（不做静默黑洞）。
   要关掉登记：`AUTO_SKILLS_REGISTRY_DISABLE=1`（本进程），或
   `.evolution/config.yaml` 写 `registry: {enabled: false}`（落盘、下次生效）。

目录规划（库可以无限长，按哈希分片，单目录不会被撑爆）：

```
.evolution/registry/
├── hosts/<host>.json                       # 主机名 / IP / 系统 / 首次 / 最后活跃
├── projects/<sha1前2位>/<sha1前10位>/      # 分片
│   ├── project.json                        # 派生快照（可重建）
│   ├── profile.md                          # 接手入口（人/Agent 都读这个）
│   └── events-<host>.jsonl                 # 事实源（只追加，永不重写）
└── index/{projects,aliases}-<host>.jsonl   # 快速检索（跨机器合并读取）
```

---

## 9. 回归测试与自检 (Regression & Self-Check)

改动本仓库后跑这五条，它们是**可执行的判据**，不是说明文字：

```bash
# 1) 台账与文档一致性
python scripts/_test_registry.py

# 2) 数据库落库容错层（需能连到实例 A）
python scripts/_test_failover.py

# 3) 守卫的守卫：破坏文档/台账必须让上面第 1 条变红
python scripts/_test_doc_tree_guards.py

# 4) 项目登记库（真实 CLI 自动登记 / stdout 契约 / 身份合并 / 钩子不外抛 / 隔离零污染）
python scripts/_test_project_registry.py

# 5) 部署同步：改了仓库还要分发到各 harness，否则改动不生效
python scripts/wizard_setup.py --deploy       # 重建快照 / 重新分发
python scripts/wizard_setup.py --check-deploy # 只检查（陈旧/失效/含凭据时 exit 1）
```

每条用例的通过/失败都在输出里逐项列出，**所以这里不写断言条数** —— 条数是实现细节，写进文档就会长期脱节（本仓库已因此改过多次）。

### 新增文件后必须同步三处（否则测试直接红）

本轮实测三次踩到：新增 `scripts/*.py` 后只提交代码，`_test_registry` 与
`_test_doc_tree_guards` 立刻报「README/SKILL 脚本树未列出该文件」。

```bash
# ① 在 README.md 与 SKILL.md 的 scripts 目录树里各加一行
# ② 若新增的是 _test_*.py，说明.md 的工具表也要登记
# ③ 改完仓库内容必须重建快照，否则报「快照陈旧」
python scripts/wizard_setup.py --deploy
```

### 写正则的两个坑（都实测踩过）

1. **零宽/控制字符必须写 `\x` / `\u` 转义，不能写字面字符。**
   字面零宽字符会被写进源文件变成不可打印字节，报
   `SyntaxError: source code string cannot contain null bytes`；
   且一次行内替换可能留下**孤儿残片行**（整行只剩 `\x0e-\x1f\x7f]"）` 这种断尾）。
   正确写法：`re.compile("[\u200b-\u200f\u202a-\u202e]")`。
2. **中文语序自由，「忽略之前的指令」和「指令被忽略」都要认。**
   单向正则会漏报；漏报比误报危险得多（误报只是噪音，漏报是把注入当正常待办）。

### 性能瓶颈在哪：实测数据，别猜

一次路由分发约 3.0 秒，**几乎全部花在落库的网络往返上**。刻意量过的分解：

| 环节 | 耗时 | 说明 |
|---|---|---|
| 18 次配置读取 | 9ms | 有缓存后；**修前 116ms** |
| MySQL ping | 193ms | ≈ 一个网络 RTT |
| **新建一次连接** | **1065~1640ms** | TCP + MySQL 握手 + 认证 |
| **复用连接上的一条查询** | **180ms** | ≈ 一个 RTT |
| cleanup_expired_traces | 0.7ms | 已节流，不重复查 |

**反直觉之处（后来者最易猜错方向）**：路由里有 17-18 次配置读取，
看起来像热点，其实只占 4%；真瓶颈是**每次落库都新建连接**——
一次分发写 2 条库 = 2 次完整握手 ≈ 2.7s。

已做的两层优化（都有守卫测试，见 `_test_conn_reuse.py`）：
1. **配置读取加 mtime 键控缓存** → 单次 6.46ms 降到 0.108ms（60×）
2. **连接复用**（`db_sync._PooledConnection`，让 `close()` 变成「归还」）
   → 2 次连续落库 3036ms 降到 404ms（7.5×）

两个必须知道的配套约束：
- **`--doctor` 的连通性自检刻意绕过连接池**。复用池里的旧连接会让
  「实时连通性」变成假话——网络已断、池里那条还没被发现坏，照样回报 OK。
  自检要的就是一次真实握手，那个 RTT 是它该花的成本。
- **改这块必须先跑 `_test_conn_reuse.py`**。复用一旦失效，功能测试全绿、
  只是变慢，没有任何信号；守卫里有计数器与变异检查专门抓它。
- 回退开关：`database.reuse_connection=false`（无需改代码即回到「每次新建」）。

### 锁内绝不做 I/O（这是实测踩出来的）

`agent_word/` 的那把 `task_coordination.lock` 只该保护**本地文件的读-改-写**
（毫秒级）。落库是跨境写入（单条 1.3~3 秒），**必须放在锁外**。

实测后果：`claim`/`done` 的落库原本写在锁内，8 个进程并发认领各自的任务时，
临界区被串成 ~20 秒，而后来的进程等 10 秒就超时 —— **8 个里失败 2 个**
（`TimeoutError` + 裸 traceback）。把落库移出锁后临界区回到毫秒级，
同一测试 8/8 全过。

判据在 `_test_concurrent_claim.py`：它用**真进程**验两条核心承诺——
同一任务并发认领必须恰好 1 个成功（0=锁成死锁、≥2=互斥失效），
不同任务并发认领必须全部成功且编号两两不同。

新增/改动 `claim`、`done`、`release` 这类临界区代码后，**必须跑它**：
临界区变长的代价不会在单进程测试里显形，只会在并发下变成随机的失败。

### 部署同步为什么是独立一环

`connect_agents()` 只在**首次向导**时执行一次，仓库之后每次提交都不会再分发。
实测后果（2026-09-22）：七个 harness 根（`.codex` / `.agents` / `.dsh` / `.workbuddy-ai` /
`.claude` / `.cursor` / Gemini CLI）的副本**全部落后一个功能**，缺了 `discover_skill_roots()` 动态根发现，
而没有任何机制会报出来 —— 每个 agent 都在跑旧代码。

因此：**改完仓库必须跑 `--deploy`**，并让 `_test_registry.py` 第 13 段把它变成硬失败。

### 两种部署形态

| 形态 | 结构 | 优点 | 代价 |
|---|---|---|---|
| 副本（`--mode copy`） | 每个根一份独立拷贝 | 兼容性最好 | 六份内容，必然漂移 |
| **链接（默认推荐）** | 七根共用一份快照 | 不可能参差；凭据只需守一处 | 改完仍要重建快照 |

`--link` 建立链接形态，`--unlink` 退回副本形态，`--deploy` 对两者都成立
（链接形态下=重建快照，副本形态下=重新拷贝），且**能自愈**：链接失效（快照
被删）时会自动重建快照并重指链接，不需要手工清理。

`--deploy` 的**失败面**是四类合起来判的：巡检出的 stale/leaked/broken ∪ 链接修复
错误（如删不掉的失效链接）∪ 副本分发错误 ∪ 快照不完整（`build_dist` 里
`.evolution` 指回真源失败、或凭据硬链接失败）。任一类非空都 `exit 1`，且此时
**不再打印 `[OK]`** —— 同一段输出里「[!] 失败」与「[OK] 全部根内容一致」并存时
人只会看到最后一行（旧实现踩过）。另外 `robocopy` 必须**直调**：经
`powershell -Command` 包一层会把它的退出码 16 压成 1，`≥8 才算失败`随即成为死代码。

`--check-deploy` 的「一致」比的是两边都全：快照里**多出**真源已删的文件、
或快照里 `.evolution` 不可达（从链接根读不到凭据），都判 `stale` 而不是 `linked`
——只比「真源有的快照有没有」会漏掉这两类，快照残缺照样 `rc=0`。

**快照位置**：`.dist/snapshot`（必须在 `.evolution` **之外**）。若放在
`.evolution/dist`，而快照内部又有指回 `.evolution` 的链接，就会形成
`dist/.evolution/dist/.evolution/...` 的无限自引用，copytree 直接 RecursionError。

**快照内的三类成员**：

| 成员 | 形态 | 为什么 |
|---|---|---|
| 普通文件 | 拷贝 | 就是要分发的内容 |
| `.evolution` | Junction → 真源 | 让运行时状态（配置覆盖层/暂存/熔断/私有技能/**凭据**）七根共用一份，而不是各看各的 |

**凭据（2026-10-02 改）：放私有层 `.evolution/secrets/`，快照里不再放任何副本或硬链接。**
`db_sync.py` 用 `SKILL_ROOT/.evolution/secrets/...` 解析，经上面
那个 Junction 指回真源，于是「每个根都读得到，但磁盘上只有一份」。早前是「硬链接进
快照」，那也做到了只有一份数据，但会在 `config/` 下多出七个名字、且让人误以为凭据
属于分发内容；现在只有一个位置，并随私人库做多端同步。

判据：**看是否散布，不看是否存在**。硬链接只有一份数据，改真源即刻全生效；副本方案
则是七份独立拷贝——实测出现过 `.claude` / `.cursor` 带着旧密码长期留在磁盘上。能读
harness 目录的人在两方案下都能读到，真正的边界是文件权限（0600）而不是藏起来。

**Windows 上的关键事实**：目录符号链接需要管理员权限（即使开发者模式已开，
实测报 `Administrator privilege required`）；**Junction 与文件硬链接都免管理员可用**
（本机既有先例：`.dsh/skills/ppt-skills` 就是 Junction）。

### 部署校验的四条口径（都是实测踩出来的）

- **不能把 mtime 算进指纹**：源与副本的修改时间天然不同（robocopy 会重写时间戳），
  用它比较会让每个根永远显示「陈旧」，校验器等于坏掉。
- **必须排除凭据文件**：副本形态下，副本里没有凭据是**正确状态**（凭据只在私有层
  `.evolution/secrets/`），拿「源有副本没有」当陈旧是误判。
- **判「有没有部署」不能用 `exists()`**：失效链接的 `exists()` 返回 `False`，
  整根会被静默跳过 —— 实测出现过「快照被移走、七个链接全失效，断言却报全绿」的假阴性。
  必须用 `os.path.lexists()`。
- **链接形态的凭据判据是 inode 相同，不是路径存在**：写成「存在即失败」会让每次
  建链接都误判并回退到 robocopy，而 robocopy 的目标正是快照目录，把 `agent_word/`
  等运行时产物又倒回快照（实测：快照 4028 文件、含 agent_word 与嵌套 `.dist`）。

凭据清理（`purge_deployed_secrets()`）必须**独立于本轮连接了哪些根**：
实测过一次漏网 —— `.claude` 与 `.cursor` 两个根的副本更早（早于首次修复），
而清理循环只遍历「本轮连接成功」的根，导致那两处各带着 3 个真实凭据
（DB 密码 / 网关令牌 / 网关地址）长期留在磁盘上。

`_test_registry.py` 覆盖两类曾经真实发生过的缺陷，改完必须重跑：

- **防 BOM 复发**：任一 `tools/*/SKILL.md` 带 UTF-8 BOM 即判失败。根因是 frontmatter 正则 `^---`
  要求文件第一个字符就是 `-`，BOM（`EF BB BF`）会让匹配失败，`description` 静默回退成「无描述」，
  症状隐蔽（技能仍在、只是描述为空）。
- **防文档脱节**：`SKILL.md` / `README.md` / `references/capability-map.md` 里的技能计数必须等于
  `tools/` 下的实际目录数；capability-map 的矩阵行数也必须相等、序号不得重复。
- **防部署脱节（第 13 段）**：各 harness 根下的分发副本必须与仓库内容一致，且不得残留本地凭据。
  判定只看共有文件的内容，并会点名是哪个根、缺几个 / 异几个。

`_test_doc_tree_guards.py` 为什么必须存在：**一条再也拦不住人的断言，和一条通过的断言长得一模一样**。
本项目实测过一次 —— 仓库根留下一个 `.bak` 文件，第 7 段断言因此常红，于是「破坏后确实变红了」
不再证明任何事，负向测试悄悄变成安慰剂。所以改了文档树相关断言后，要跑第 3 条：
它在临时副本里逐个破坏文档结构（删一个 scripts 条目 / 删整段 tools 子项 / 删整段 scripts 子项 /
删整段 scripts 块 / 删一行矩阵），要求真断言**必须**变红，并额外要求杂散 `*.bak`、`*.swp` **不得**触发断言。
原始文件全程不被修改。

两条都是 `exit 0/1`，可直接接进任何 CI 或 pre-push 流程。

---

## 10. 跨 Agent 私有记忆层 (Shared Agent Memory)

DSH / Codex / Claude / Cursor / Gemini 各自把「长期记忆 + 用户档案 + 项目关键记忆」写在自己家的目录里
（`~/.dsh/memories`、`~/.codex/AGENTS.md` …）。换一个 agent 就换一份记忆，谁也读不到别人记下的东西，
同一台机器上还会同时存在多份互相漂移的副本。`scripts/agent_memory.py` 把「记忆」从「某个 agent 的私有
目录」里拆出来，放进私有层 `.evolution/memory/`（私有库 `skills-private`，**不是公开库**），给所有
agent 同一套入口。

### 10.1 落点与命令

```text
.evolution/memory/
├── config.yaml          # sync.enabled 开关 + 各 agent 落点
├── MEMORY.md            # 全局长期记忆（条目格式与 DSH 一致）
├── USER.md              # 用户档案
├── MEMORY-archive.md    # 归档轨（主文件被替换/过期的旧条目）
├── USER-archive.md
├── AGENTS.md            # 跨 agent 共享规则（优先收录 ~/.dsh/AGENTS.md，没有才用 ~/.codex/AGENTS.md）
├── tombstones.jsonl     # 删除墓碑：被删条目不再被快照拉回（随私有库同步）
├── daily/YYYY-MM-DD.md  # 每日日志：一天一个文件
└── projects/<id>/       # 项目级 MEMORY.md / KEY.md / *-archive.md
```

```bash
python scripts/agent_memory.py status                 # 落点 + 文件数 + 同步开关
python scripts/agent_memory.py read memory            # 读全局长期记忆
python scripts/agent_memory.py append daily --text "今天做了什么"
python scripts/agent_memory.py append project --project "D:\\proj\\demo" --text "项目级结论"
python scripts/agent_memory.py search 污染清理         # 跨文件搜索，输出 相对路径:行号
python scripts/agent_memory.py import                 # 从 agent 目录导入（幂等）
python scripts/agent_memory.py export                 # 写回 agent 目录（私有层为准，覆盖前留档）
python scripts/agent_memory.py import-agents          # 收录全局规则（优先 ~/.dsh/AGENTS.md）
python scripts/agent_memory.py config --set sync.enabled=true
```

### 10.1.1 五轨能力：分层注入 / 分支感知 / 归档维护

轨道与注入范围（与 DSH 五轨同构：任何 agent 可直接读这些 `.md`，也可调 CLI）：

| 轨 | 文件 | 注入 | 用途 |
|---|---|---|---|
| user | `USER.md`（+`USER-archive.md`） | 每会话 | 用户偏好与习惯 |
| memory | `MEMORY.md`（+`MEMORY-archive.md`） | 每会话 | 全局事实、环境与惯例 |
| key | `projects/<id>/KEY.md`（+`KEY-archive.md`） | 仅当前项目，且按 git 分支过滤 | 项目约定、决策、踩坑 |
| project | `projects/<id>/MEMORY.md` | 不注入 | 项目进展流水，按需读 |
| daily | `daily/<date>.md` | 不注入 | 当天日报，按需读 |

条目格式 `[id:xxxxxxxx] [YYYY-MM-DD] [git <分支>] 正文`：`[git <分支>]` 可缺省=全部分支可见，
有标记则只在对应分支注入；当前分支未知（不在 git 仓库里）时只注入无标记条目——宁可少注入，
也不把别的分支的约定当成当前分支的。`daily` 写入时自动带来源分支，跨分支回顾不会张冠李戴。

`inject` 的分支来源：**不传** `--branch` 才自动探测（传项目目录时探该目录，传已绑定 id 时探它的
绑定路径，都没有才用当前工作目录）；**显式传 `--branch ""`** 表示「按未知分支处理」，只注入无分支
标记的条目。

```bash
python scripts/agent_memory.py inject --project . --budget 6000     # 会话开头注入段（user+memory+key）
python scripts/agent_memory.py inject --json --branch dev           # 机器可读；KEY 按 dev 过滤
python scripts/agent_memory.py append key --project . --text "只在 dev 生效" --branch dev
python scripts/agent_memory.py archive memory <条目id或完整正文>      # 移到 MEMORY-archive.md
python scripts/agent_memory.py delete memory <条目id或完整正文>       # 精确删除（不可恢复）
```

匹配规则：**8 位 id** / **整条原文** / **去掉 `[id:..] [日期] [git ..]` 前缀后的完整正文** 三种精确匹配，子串一律不算（「短条目包含于长条目」时子串匹配会删错那条）。预算按字符计、从最新条目往回取，超了标 `truncated` 并报出实际用量；三轨共享一份预算，顺序是 user → memory → key。

四条持久化与安全口径：
- **归档/删除不会被快照复活**：`import` 会剔除已归档（对应 `*-archive.md`）与已删除（`memory/tombstones.jsonl` 墓碑）的条目。墓碑随私有库同步，因此「删除」在多端一致（另一端也不会被自己的快照拉回来）。
- **删除只支持按条目分轨**：`daily/` 与 `AGENTS.md` 不按 `§` 分条，`delete` 直接拒绝（否则「删一条」等于清空整日日志或全局规则同理 `append` 也只接受 `memory`/`user`/`key`/`project`/`daily`：`agents` 与两轨归档是整份文件，往里追加条目会破坏格式、且之后无法被 `delete` 管理，一律拒绝。误删后要恢复：把条目正文写回主轨并从 `tombstones.jsonl` 删掉对应行。
- **写文件永远不出记忆层**：项目 id 只接受单层安全名，落点必须是 `memory/projects/` 之内（绝对路径、`.`/`..`、盘符、junction 一律拒绝）。
- **根级文件与项目轨同受落点围栏**：`MEMORY.md` / `USER.md` / `AGENTS.md` / 两轨归档 / `daily/` / `projects/index.json` 全部经 `_landing(rel)` 校验——判据不是「解析后仍在记忆层内」，而是「**解析后的父目录正是该 rel 应在的那个目录**」。为什么必须更严：`memory/projects` 本身被预置成层外 junction 时，落点与根同向解析，只判「在层内」会恒为真（实测 `append key` 把 KEY.md、`bind` 把 index.json 直接写到层外）；`projects/<id>` 指回记忆根时还会跨轨覆写全局 `MEMORY.md`。三类越界（层外链接 / 跨轨链接 / 文件被换成链接）现在都在写之前返回 None 并拒绝；同目录 symlink（`MEMORY.md` 指向 `config.yaml`）与 NTFS 硬链接（`st_nlink > 1`，无需管理员即可建）同样拒绝。判「是不是链接」也不能只看 `FILE_ATTRIBUTE_REPARSE_POINT` 这一位：APPEXECLINK（WindowsApps 下的 `bash.exe`，`st_reparse_tag=0x8000001b`）与 OneDrive 云端占位（0x9000xxxx）同样置该位，但指向的是真实可读内容，按属性位判会把正常目标误拒成「预置链接」；只认 `IO_REPARSE_TAG_SYMLINK`(0xA000000C) 与 `IO_REPARSE_TAG_MOUNT_POINT`(0xA0000003)。目录位与文件位同口径：`daily/`、`projects/<id>/` 是悬空链接时计入 failed 并进 errors，不许静默消失（否则 `list`/`export` 少整层仍报 `[OK]`）。自环/循环链接上 `resolve()` 会抛异常（3.11 是 `RuntimeError: Symlink loop from ...`），纳管入口必须先接住再拒绝——那是「拒绝写入」，不是程序崩溃。
- **归档轨只做并集、不整份覆盖**：`*-archive.md` 在 import/export 时按条目 id（无 id 按整条正文）求并集并保留前言；另一端（DSH / 另一台机器）独自归档的条目不会被这边覆盖掉。确需「照源侧覆盖」用 `--force`（逃生口，不做并集）。
- **读失败绝不退化成「空写」**：覆盖前留档 `_backup`、归档/删除回写 `_rewrite_entries`、追加入口 `append_entry` 三处一律严格读；读失败就跳过并报错——绝不写空留档、不写空文件头、不把新条目粘到上一条正文上（否则 `--force` 会把旧留档或文件头抹成 0 字节还报 OK）。来源侧读取（`_read_source`）对 `FileNotFoundError` **抛出**而不是当空内容——枚举之后源消失时，`--force` 不会把目标写成 0 字节还报 `copied`。
- **探测不抛栈，且失败必须计数**：`Path.is_file()` / `is_dir()` / `iterdir()` 在目录属性级权限拒绝（EACCES）时是**抛出**而不是返回 False；`_rel_files()` 逐项捕获并把每个漏掉的条目计入 `failed`（只打印告警会让「有文件没同步」也报成功），`import_from` / `export_to` 的根目录探测失败同样计 `failed`；`import-agents` 对**显式指定的来源**探测失败一律报 `error`，绝不悄悄改用默认来源（那会用另一份规则覆盖共享 `AGENTS.md`）。

任意外部 agent 不需要懂 Python 也能用：直接读这些 `.md` 文件即可；要写就调上面的 `append`。

### 10.2 三条设计约束

- **只搬「记忆形状」的文件（白名单，不是黑名单）**：`MEMORY.md` / `USER.md` / `*-archive.md` /
  `TODOS-*.md` / `daily/*.md` / `projects/<id>/{MEMORY,KEY}*.md`。DSH 的 `prompts.json`（9.9MB）、
  `*.bak-*`、`session-orch/`、以及 3 个项目级嵌套 `.git` 一律不进来 —— 它们要么是运行期状态，要么会把
  私有库撑爆，要么会在 git 里变成子仓库引用（gitlink）。黑名单的宿命就是漏，所以只写白名单。
- **跨端同步默认关闭**。开关是 `memory/config.yaml` 的 `sync.enabled`。注意它随私有库
  同步，所以是**全局开关**：克隆本库的新机器一落地就是库里记的值（开启后为 `true`）；`DEFAULT_CONFIG`
  里的 `false` 只对「从没有过私有库」的首次初始化生效。关闭时有两道闸，缺一不可：
  ① `.git/info/exclude` 写入 `memory/`（**本机生效**，而不是写进被同步的 `.gitignore`——那样任何
  一台机器打开开关都会被挡住、改动本身还会进 diff）；② **pathspec `:(exclude)memory` 同时作用在
  `git add -A` 与 `git status` 上**。为什么必须要第二道：**info/exclude 只对未跟踪文件有效**，
  而 `memory/` 一旦入库（用户开过同步就是已跟踪），关开关也拦不住 `git add -A` 把改动提交上去
  ——这个漏洞被独立复查抓到过。只在 add 上挡、不在 status 上挡也不行：工作区会永远显示「有改动」，
  `has_changes` 恒真、`did_work` 判空失效，噪音提交立刻回来。
  判据（`_test_auto_sync_lock.py` 的 T9，含反向对照与两处变异检查）：关闭态下改一个**已跟踪**的
  `memory/MEMORY.md`，`git status --porcelain` 全量能看到它、但带 pathspec 的 status 是 0 行、
  `diff --cached` 里没有它、回执补轮照常成功；切回开启态同一处改动立刻进暂存。
- **打开同步后，「调用即推送」会把 DSH 的九类记忆一起带上私有库**：每次 `sync_private_evolution`
  在 `git add -A` **之前**调 `agent_memory.pull_from_dsh(journal=False)`，把
  `projects/<id>/MEMORY.md`（项目日志）、`KEY.md`、`KEY-archive.md`、`daily/*.md`、`USER.md`、
  `MEMORY.md`、`USER-archive.md`、`MEMORY-archive.md`、`AGENTS.md` 快照进 `memory/`，
  再由同一轮 add+commit+push 上云。三条硬约束：① `journal=False`——import 里那句
  `journal_record` 写的是 `journal/`，而 `journal/` 本身要被提交，写在 `git add -A` 之前就等于
  「本轮必然有改动」，`did_work` 的判空守卫会失效、并发后到者每轮凭空产一个纯噪音提交；
  ② **先比内容再比 mtime**——DSH 每轮都重写当天日志，只看 mtime 会把「内容没变只被 touch」
  也算成一次改动；③ 快照失败只告警、绝不阻断其余内容推送。
- **写入是追加式**，条目与 DSH 同格式：`[id:xxxxxxxx] [YYYY-MM-DD] 正文`，条目之间单独一行 `§`。
  两个 agent 读同一份文件时格式不打架。

### 10.3 项目 id 与「同一个项目」的判定

`project` / `key` 作用域需要项目 id。DSH 的 id 是它内部算法，本模块**不猜**：

- 已绑定（`python scripts/agent_memory.py bind "<项目路径>" --id <id>`）→ 用绑定；
- 否则用 `md5(规范化路径)[:12]` 派生，稳定但不是 DSH 的 id。

所以跨 agent 认同一项目的前提是**显式绑定一次**。显式绑定后，同一个项目在任何 agent 里
都会得到同一个 id，跨 agent 的经验才能落在同一处。

### 10.4 已知边界

- `~/.dsh/memories` 本身是一个 git 仓库（含 `.gitignore` 白名单与 3 个项目级子仓库），**不搬迁、不
  junction**：直接接管会把子仓库带成 gitlink，并且会破坏 DSH 自己的项目记忆同步。两者靠 import/export
  对齐，而不是靠共享同一个目录。
- 首次导入的坑：`init` 建的空 `MEMORY.md` / `USER.md` mtime 必然比源文件新，若只按 mtime 判会**永久挡住**
  真实内容。判据是「空占位（size=0）不算已有内容」，用例在 `_test_agent_memory.py` 第 6 段。
- `~/.dsh/AGENTS.md` 是 DSH **实际使用**的全局规则（所有工作区生效），`import-agents` 以它为准；
  `~/.dsh/AGENTS.md` 不存在时才退回 `~/.codex/AGENTS.md`。两者路径都能在 `config.yaml` 的
  `agents.dsh_agents` / `agents.codex_agents` 改。（早前版本记的是「`~/.dsh/AGENTS.md` 不存在」，
  那是当年的实测，现已不成立。）
