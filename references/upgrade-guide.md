# 升级、验证与恢复

本文适用于从已有安装更新，也适用于第一次连接多个客户端。请从保存源码的目录操作。客户端的链接可能指向 `.dist/snapshot`，该目录会在重新部署时替换。

## 升级前

1. 确认源码目录和客户端入口。记录当前提交、未提交改动以及哪些客户端共用同一个快照。
2. 备份需要保留的代码、独立运行包和本地自定义。单独保管私有区的备份。复制时跳过快照里的目录链接，避免把私有资料混入源代码包。
3. 有正在处理的任务时先用 `board` 核查租约。先让旧脚本的写入结束，再一起更新会改台账的客户端。整包替换后请重启仍在运行的插件或 Python 宿主，避免新入口继续使用旧缓存里的模块。切换期间只由统一的新版核对和恢复未完成的登记。旧版进程若停在首次建表、同号接管或收尾中间，恢复后可能覆盖已有记录。发现 `.nm-pending.json` 时保留文件，不要让旧脚本继续写入或手工删除恢复记录。
4. 确认私有库有无未提交改动或待推送历史。评估期间可以临时关闭自动推送。此选项不会禁止用户主动调用 Git 或执行手动同步。

```powershell
$env:AUTO_SKILLS_SYNC_DISABLE = '1'
git status --short
git rev-parse HEAD
python scripts/wizard_setup.py --status
python scripts/nm_register.py board --root ../my-project
```

Bash 下用 `export AUTO_SKILLS_SYNC_DISABLE=1` 设置相同开关。旧版本可能没有新增查询选项，先在独立的源码目录中预演新版。已有本地改动时请在独立分支或工作目录合并，保留未提交文件和暂存区。不要用整个下载包覆盖现有安装。

旧任务补发租约时，锁中缺失的开始时间会从同一任务、同一持有者的进行中登记行读取。无法核实的历史记录会保留。旧脚本可能留下重复的进行中行或未记录的释放事件，当前占用请以 `board` 为准。

## 准备源码

干净的 Git 克隆可以在确认分支与上游后使用快进更新。出现分歧时停下来核对本地改动。已有部署保留的 `.evolution/`、`agent_word/`、`.dist/` 和另行安装的依赖均应独立处理。

```sh
git status --short --branch
git fetch origin main
git diff --stat HEAD origin/main
git merge --ff-only origin/main
python -m pip install -r requirements.txt
python -m pip install markdown-it-py
```

安装依赖只影响当前 Python 环境。旧版 Windows 终端或重定向管道若显示乱码，可用 `python -X utf8 scripts/auto_router.py --list`，同时让接收端按 UTF-8 解码。建议使用独立虚拟环境。`markdown-it-py` 是完整文档测试的附加依赖，基础路由无需安装它。

## 验证候选

在独立的源码目录中预览候选版本，核对选择的成员、缺少的可选程序和当前项目设置。新安装需要首次配置时，在源码目录中运行 `python scripts/wizard_setup.py --auto`。正式路由也可能触发首次引导。已经部署的客户端独立副本不能运行 `--auto`。

```sh
python scripts/auto_router.py --version
python scripts/auto_router.py --list
python scripts/auto_router.py route --dry-run "修复导出末行缺失"
python scripts/sync_skill_counts.py --check
python scripts/run_checks.py --quick --jobs 3
python scripts/run_checks.py --jobs 3 --json
```

`run_checks.py` 只运行项目中的离线测试。各套件使用临时 HOME、测试配置、临时数据库和本地 Git 身份。请只在信任的代码上运行，临时目录和网络限制用于防止误操作。`--list` 可查看当前可用套件，`--suite` 可重复使用。出现失败时用 `--log-dir` 指定本地诊断目录，分享日志前先检查内容。

`--jobs 2` 和 `--jobs 3` 会将耗时较长的私有库测试分到独立的临时副本中，共用同一个并发上限。每个进程独立发现完整用例，分组后复核实际执行数和各组清单的一致性。结果仍按一个套件汇总。`parts` 表示分组数，`cases` 表示核对过的用例总数。任何一组失败或缺失都不能算作全套通过。`logs` 列出各组保留的异常日志，`log` 指向主要问题。使用 `--jobs 1` 可以顺序复核。

```sh
python scripts/run_checks.py --suite private_sync_policy --suite knowledge_entries --suite vector_store --jobs 3
python scripts/run_checks.py --suite deploy_guards --suite concurrent_claim
```

退出码 0 表示所选套件完整通过，1 表示存在失败，3 表示没有执行全部所选套件。离线回归检验 SQLite、临时仓库、模拟服务和本地适配器，不代表实机 MySQL、远端账号、通知渠道或外部向量服务连通。

测试报告中的 `results[].hints` 只列出从失败或跳过记录中识别出的环境问题，保留原始退出码和断言结果。先在出错时使用的同一解释器和终端下检查。

| 提示 | 处理方法 |
| --- | --- |
| `git_runtime_denied` | 确认 Git 的本机子进程可以启动。临时仓库之间的克隆、推送和快进也依赖这些进程，仅能运行 `git --version` 不足以验证。在具备这些能力的环境重跑受影响的套件 |
| `symlink_unavailable` | 查看未执行的文件链接和目录链接测试，在支持相应链接的环境中补测。Windows 的目录联接成功不代表文件符号链接也可用 |
| `snapshot_busy` | 将终端和编辑器的工作目录切回最初的源码目录，关闭占用快照的程序，核对写入权限。Windows 的虚拟环境启动器可能仍占用原工作目录。先检查入口现状，再从源码目录重试部署 |

### 区分预览和正式派发

`route --dry-run` 仅计算路由。正式派发若发现配置不可用，可能返回含 `preview: true`、`warning_code` 和 `recovery_hint` 的预览结果。此时未写入统计或同步派发。按提示核对本机配置文件、YAML 格式和依赖，保留原文件，再决定是否重试。自动化调用应检查这些字段，不能仅根据进程退出码认定已完成派发。

## 配置变化

| 范围 | 升级后的行为 | 需要核对的内容 |
| --- | --- | --- |
| 成员 | 分开报告分发目录、可选成员和本机扩展 | 依赖旧 `total_bundled_members` 的客户端按实际用途换字段 |
| 任务 | 新认领带 `lease_id`，后续操作使用 `--lease` | 旧记录按旧格式兼容。新认领后保存新租约，参见 [协作指南](../tools/nm-skills/SKILL.md) |
| 数据库 | 默认关闭，运行时读取本机配置 | 需要 MySQL 或 SQLite 时显式设置 `database.enabled: true` 并核对 `type` 和各数据流 |
| 私有库 | 按路径、内容、暂存状态和历史筛选 | 旧仓库升级前先看已跟踪的排除项 |
| 知识 | 待审、批准、拒绝、撤回分别处理 | 既有笔记不会自动变成知识条目。按项目逐条核对 |
| 外部适配器 | 向量检索按调用显式开启 | 没有模型时可保留本地字面检索 |

个人选项放在 `.evolution/config.yaml`。以下示例仅展示要合并的段落，启用前保留已有配置，避免同名顶层键重复出现。同步策略从本机私有覆盖层读取。

```yaml
private_sync:
  auto_push: false
  sync_registry: true
  sync_journal: true
  sync_stats: true
  sync_handoffs: false
knowledge:
  sync_approved: false
database:
  enabled: false
```

`auto_push: false` 适合迁移期间持续暂停自动推送。兼容已有安装时，未设置此项且已显式绑定私有远端的仓库默认开启自动推送。缺少远端不会自动创建远端。记忆同步另由 `.evolution/memory/config.yaml` 中的 `sync.enabled` 控制。

## 检查私有库

```sh
python scripts/sync_evolution.py --plan --json
python scripts/auto_router.py sync-private --status
python scripts/sync_evolution.py --explain config.yaml --json
```

用 `--explain` 核对单个文件，路径从私有库根目录算起。例如 `config.yaml` 或 `knowledge/approved/ENTRY_ID.json`。也可运行 `python scripts/auto_router.py sync-private --explain config.yaml --json`。`path_allowed` 表示所在路径符合规则，`selected` 表示本轮是否选中，`reason` 和 `hint` 说明原因及处理办法。`content_checked` 只说明本次是否检查了工作区文件的正文。它为假时，仍可能按规则检查 Git 中的批准版本。`tracked` 为真而 `selected` 为假很常见，例如文件已跟踪且没有变化，或历史文件已改为仅限本机。

启用批准知识同步后，指定已批准条目的 `--explain` 还会按该路径核对本机已有的 Git 历史。`history_scope` 为 `approved-path` 时，`history_changes` 和 `incoming_changes` 表示两端对应路径的变化数。`history_reasons`、`incoming_reasons` 和 `history_hint` 用于排查版本变化或撤回。`selected` 仅说明当前工作区是否选中该文件。整批能否同步请结合 `--plan` 判断，引用信息都来自本机，不会在预演时刷新远端。

当 `reason` 为 `memory-off` 时，请同时查看 `memory_issue`。没有这个字段通常表示本机未启用记忆同步。若有这个字段，先看 `hint`，逐项核对记忆目录、配置文件位置、读取权限、UTF-8 编码和 `sync.enabled` 的布尔值，再重新预演。配置无法确认时会保留本机文件，跳过记忆入库。

### 如何理解全库预览

| 字段 | 如何判断 |
| --- | --- |
| `selected`、`categories`、`deletions` | 当前符合提交规则的改动总数、分类计数及其中的删除数 |
| `tracked_in_scope`、`tracked_categories` | 按当前路径、文件类型和撤回标记统计的已跟踪范围及分类，包含用户已暂存删除的原路径。此项不代表内容已核准 |
| `excluded`、`reasons` | 本轮留在本机的改动与分类原因 |
| `prestaged`、`conflicts` | 已经由用户暂存的项目、尚未解决的冲突 |
| `tracked_excluded`、`tracked_reasons` | 已跟踪且路径、文件类型或撤回标记不符合当前规则的条目。工作区干净时也可能大于零 |
| `pending_commits`、`history_blocked`、`history_reasons` | 本地跟踪引用推算的待推送提交及阻断原因 |
| `memory_filter_issue` | `memory-filter-pending` 表示旧版本仍在本机排除记忆文件。确认确实希望开启记忆同步后，用 `agent_memory.py config --set sync.enabled=true` 刷新，再单独查看预览 |
| `operation_pending` | 仓库是否仍有未完成的 Git 操作 |
| `remote_issue` | 远端是否存在多重目标、推送地址不一致或其他配置问题 |
| `auto_ready` | 本机配置、分支和历史是否满足自动同步前提。禁用环境变量会使其为假 |
| `auto_lock_present` | 本机是否已有自动同步锁。锁文件存在时，先核对占用它的进程 |
| `remote_checked` | 预览不联网，值为 `false`。本地引用可能落后远端 |

例如，`tracked_categories.memory` 为 10 而 `categories` 为空，说明当前有 10 个已跟踪的记忆路径符合范围，本轮没有选中任何改动。`docs` 表示允许的根目录文档和忽略规则。预览只显示固定分类和计数，未识别的目录名不进入分类。冲突文件只计入 `conflicts`，不会因同一路径有多个索引版本而重复统计。

`tracked_excluded` 不统计历史中所有不合规的正文。预览会检查本轮需要审核的改动，不会逐一读取所有未变化的已跟踪文件。对于具体路径，用 `--explain` 核对当前准入情况。永久排除的文件只查元数据，正文不会出现在结果中。对已暂存删除的排除项，`--explain` 会保留原排除原因并显示 `tracked: true` 和 `staged: true`。其他排除项如显示 `staged: null`，表示未进一步核对工作区状态。

自动同步使用独立的候选索引，保留用户已暂存的改动。未发布的提交中只要包含被禁止的变更，后续提交删掉同一个文件也不能让早先提交自动通过。出现分歧、冲突或内容风险时保留现场，先核实本地和远端差异。

`--plan` 和 `--status` 不联系远端。需要取回变更时，`python scripts/sync_evolution.py --pull` 会联系已绑定的私有远端，核查新增提交后再尝试快进本机 `main`。先确认工作区清洁、分支一致，并备份重要改动。发生分歧时先人工核对。同步程序不会代替用户暂存现场、变基或强推。

安装或移除私有技能时，附带的同步同样受 `auto_push`、`AUTO_SKILLS_SYNC_DISABLE` 和隔离设置约束。`--no-push` 可跳过本次技能操作附带的同步。设置了自定义测试用的知识目录、知识库登记表或旧库配置路径时，自动同步也会停用。手动同步仍可能联系远端。

`history_reasons` 出现 `approval-changed` 时，有未发布的批准版本和工作区或暂存区不一致。重新提交已经撤回的内容不会让旧版本自动恢复推送。先核对 `kb audit`、审批内容和 Git 暂存状态。已有 `origin/main` 时，可在私有库用 `git log --oneline origin/main..HEAD -- knowledge/approved` 查看受影响提交。核实后再决定如何处理，检查程序不会重写历史。已经发布的版本可以通过合规的删除提交撤回。

操作日志按用途分开。`journal/local/` 中的个人笔记和明细只在本机保存。`journal/v1/` 仅接受约定的事件字段，是否同步仍由 `private_sync.sync_journal` 控制。旧的 `journal/ops-*.jsonl` 留在原处供查看。`python scripts/op_journal.py --paths` 可以查看本机日志位置，`--tail 20` 汇总本机近期记录。不要将本机日志粘贴到公开工单。

文件被忽略不会清除已提交版本。过去已纳入仓库的个人配置、凭据和原始日志应单独核查。需要处理已泄露的凭据时，先按服务提供方流程撤销或轮换，再与仓库管理员确认清理范围。升级脚本不会自动清空暂存区、撤销跟踪或重写提交历史。

新知识的审批和撤回流程见 [知识准入和向量接口](knowledge-and-vectors.md)。默认排除原始笔记、草稿、撤回标记和向量索引。工作区内已有本机私有配置不会自动拷贝给另一台设备。

自动同步会核对锁记录里的进程。只要进程仍在运行，或系统无法判断有效进程号的状态，就不会仅凭锁的年龄接管。若长时间无法同步，请核对 `.evolution/auto_sync.lock` 的进程号、记录时间和本机进程启动时间。确认所有相关自动同步进程已退出后，才可把遗留锁移到私有目录之外备份，再检查状态。保留 `.*.autoskills.guard` 文件，它们供多个进程共用。

### 保留手写入口和重建摘要

重新运行私有库初始化时，只会补齐缺失的 `PROJECT.md` 和 `TIMELINE.md`。`preserved_entries` 是保留的入口文件数。即使标题仍写着自动生成，已有正文也会保留。`init --dry-run` 用于检查计划，`init --yes` 可能创建远端并推送，只应在确认目标和授权后执行。遇到 `target-changed` 或 `scope-changed` 时，先检查远端、范围和工作区。本机可能已有提交，确认内容后再操作。

需要重建时，请先备份手写内容。从下表选择一条执行。重建会替换对应的本机入口文件，提交和上传另行进行。

| 用途 | 命令 |
| --- | --- |
| 按成员表重建项目说明 | `python scripts/private_repo.py project` |
| 重建完整的本机时间线，可能包含仅限本机的日记 | `python scripts/private_repo.py timeline` |
| 按当前同步开关重建用于复核的时间线 | `python scripts/private_repo.py timeline --for-sync` |

用于同步的时间线会先检查整篇日记，再提取摘要。日记含有原始会话、具体联系方式或本机路径时，摘要只提示当天有日记，原文仍保留在本机。记忆同步关闭时，日记不会加入共享摘要。

旧版本的摘要可能只留下原文前半段，无法据此判断完整来源是否适合共享。现有文件不会自动改写。备份维护过的项目材料后，可用 `python scripts/project_registry.py rebuild` 从现有记录重建项目摘要，再按需重建用于同步的时间线。保留完整本机记录时可用 `python scripts/project_registry.py show --pid PROJECT_ID` 核对原始项目。

随后运行 `python scripts/sync_evolution.py --explain TIMELINE.md --json` 核对单项，再用 `--plan --json` 核对整批选择。即使选择了 `--for-sync`，实际文件仍须通过准入检查。

### 分开保存项目标识和本机路径

多个客户端写入同一个项目登记库时，请一起升级。新版在 `registry/.local/locks/` 里共用写入锁，临时目录不同的进程也会依次写入。与旧版并行时，只有使用相同临时目录和相同锁路径的进程才能共用旧锁。切换期间请暂停旧版写入，保留目录内的锁文件。

新登记的项目用稳定标识和精简记录跨机器协作。本机路径单独保存在 `registry/.local/`，自动同步会排除这个目录。旧项目记录中若含本机绝对路径，原件留在原处。可以先检查是否需要补充可移植的记录。以下前两条命令仅预览，`PROJECT_ID` 换成该项目的十位小写十六进制标识。

```sh
python -B scripts/project_registry.py migrate-paths --json
python -B scripts/project_registry.py migrate-paths --pid PROJECT_ID --json
python -B scripts/project_registry.py migrate-paths --pid PROJECT_ID --apply --json
```

`ready` 表示可补齐缺失信息，`user-changes` 表示项目有待处理的用户改动。只有确认项目后才运行带 `--apply` 的命令。它只处理该标识，不改写旧原件、用户已暂存的内容和 Git 历史。完成后再次查看同步计划。拉取快进的详情只写入本机日志，避免两个客户端仅因记录彼此的拉取而反复产生提交。

旧项目的 `project.json` 损坏时，先备份并用 `python scripts/project_registry.py doctor` 核对。`python scripts/project_registry.py rebuild` 会写入重建结果。它从事件流恢复可用字段，把损坏的原件单独保存在 `registry/.local/recovery/`。完成后再次运行检查。返回非零时保留备份，检查失败项目和相应事件流。

### 接收端只有项目摘要时

另一台机器可能只收到允许共享的项目简介和索引。`list`、`find`、`show` 和 `doctor` 会提示资料不完整。此时请先核实项目身份。新增的本机事件会单独记录，系统不会把摘要当成完整事实来还原项目历史。

用 `python scripts/project_registry.py list --json` 或 `python scripts/project_registry.py find 关键词 --json` 核对条目。`summary_only: true` 表示只能核实共享摘要。`rebuild` 只把成功重建的项目计入 `projects`，跳过的摘要项目单独计入 `partial_projects`。只要有一个摘要项目，`index_preserved: true` 表示整份总览和索引均保留，防止用部分数据覆盖完整记录。取得完整且可核实的事实来源后再重建。旧客户端可以读取原有事件格式，在执行重建的机器上也需要本版保护措施。

### 跨机器复用项目记忆

机器间用相同项目标识关联，绝对目录可以不同。`memory/projects/index.json` 是本机绑定表，始终从自动同步排除。只有确认愿意共享相应记忆时，才在两台机器分别开启记忆同步。如果只想同步经过审核的知识，无需开启记忆同步。

1. 在两台机器上分别核对私有远端与 `main` 分支。通过 `python scripts/agent_memory.py status` 检查开关。如需启用，执行 `python scripts/agent_memory.py config --set sync.enabled=true`。
2. 首台机器执行 `python scripts/agent_memory.py bind ../my-project --id demo`。先用 `--plan --json` 查看准备同步的内容，确认后再显式同步。`--no-notify` 只抑制通知，仍会上传。
3. 第二台机器核对目标与工作区后执行 `python scripts/sync_evolution.py --pull`。用 `python scripts/agent_memory.py projects` 核对标识，将第二台机器的实际目录绑定到同一个 `demo`。
4. 用 `python scripts/agent_memory.py read key --project ../my-project` 核对活动记录。归档和本地目录绑定分别保留，不要复制另一台机器的绑定表。

## 工具安装异常

```sh
python scripts/auto_router.py install-skill --status
python scripts/tool_onboarder.py --status
```

两条命令都只查询本机安装状态。`clear` 表示没有待核查项。`pending` 表示有进行中或未完成的安装记录。先确认是否仍有进程在安装，核对临时目录里的意图记录、原目录备份和台账。确认保留内容并备份后再手工移出残留项，复查成功后按需执行 `python scripts/tool_onboarder.py --scan` 更新台账。`error` 表示状态无法读取，此时不要覆盖安装。`pending` 和 `error` 都返回非零退出码。

在共享快照上扫描或增删私有技能时，默认写入已核实的源码 `.evolution/custom_skills/`。公共工具请从源码目录维护。独立副本需要在自己的 `.evolution/config.yaml` 确认 `is_configured: true` 并使用默认私有目录。入口异常时从源码运行 `python scripts/wizard_setup.py --check-deploy`，避免在错误的快照目录内新建私有区。

若配置了 `evolution_vault.custom_skills_dir`，相对路径从技能源码根目录算起。`.evolution/` 下专用于技能的一级普通目录可在本机维护，例如 `.evolution/team_tools`。非默认目录不参与自动同步。外部目录只允许查看已登记的成员，不会自动扫描或改写。更换目录不会搬迁旧技能。先核对 `install-skill --list` 和 `--status`。

| 提示 | 处理方法 |
| --- | --- |
| `EXTERNAL_CATALOG` | 到外部目录所属工具中维护对应台账 |
| `UNSAFE_PRIVATE_ROOT` | 检查是否误用多层路径、链接、已有功能目录或混有其他资料的目录 |
| `UNVERIFIED_CATALOG` | 检查 PyYAML、配置是否可读和路径字段的类型 |
| `CATALOG_CHANGED` | 操作期间目录配置改变，先核对新旧台账，再重新预演 |

台账检查返回 `INVALID_CATALOG` 时，先备份当前 `registry.json`，检查重复字段、非有限数字和 `tools` 的结构。修复后再运行 `python scripts/auto_router.py install-skill --status`。私有台账无法解析时，路由和 `--list` 会跳过该目录并报告 `INVALID_PRIVATE_CATALOG`，其余有效目录仍可使用。

## 已启用数据库的安装

新安装默认关闭业务落库，向量索引使用独立开关。旧配置若只提供完整连接信息，省略 `enabled` 可能仍会启用落库。升级时请明确设置 `database.enabled`，核对目标实例及各条数据流。只想预览技能台账范围时，可在落库关闭的情况下运行以下命令。它不会连接数据库或创建离线队列。

```sh
python scripts/db_sync.py --sync-skills --dry-run
```

本次升级为自动路由和技能台账增加两项独立设置。以下为默认值。如需调整，请将对应项合并到本机 `.evolution/config.yaml` 已有的 `database` 节下。只接受布尔值 `true` 开启。

```yaml
database:
  capture_route_context: false
  include_custom_skills: false
```

- 自动路由保留档位、主要技能和步骤摘要，返回给调用方的计划保持完整。`capture_route_context` 开启后，审计和执行轨迹可能包含原始提问、步骤说明、工作目录及本机路径。请先确认保存位置、访问权限和保留期。显式提交的 `trace`、任务登记及应用直接提交的业务数据仍按各自接口处理。
- `--sync-skills` 默认只同步公共台账。`include_custom_skills` 开启时另包含默认私有技能目录中已登记的名称、分类、相对位置、文件是否存在和内容指纹。私有说明和正文仍留在本机。旧队列没有明确授权范围时只同步公共技能。重放不会因设置变化自动扩大原有范围。
- 上述开关控制后续写入。已有数据库记录、旧队列、备份和历史提交不会因此清除。自动派发事件补传时会按当前设置再次检查。隔离测试只在指定的临时 SQLite 文件及相邻的 `state/` 中保存状态。

启用数据库后，先检查当前目标和已有表，在备份及授权范围内执行写入操作。

```sh
python scripts/db_sync.py --doctor
python scripts/db_sync.py --status --strict
```

只读探测会核实 SQLite 文件在查询前后保持一致。发现 WAL、回滚日志或并发写入时，会提示稍后重试。请等待其他进程正常结束事务并关闭连接，保留原有日志。若持续无法检查，请先按数据库自身的备份和恢复流程处理。可参阅 [SQLite 的 WAL 只读访问说明](https://www.sqlite.org/wal.html#read_only_databases)。

同一数据库服务多个项目时，请为任务使用全局唯一的编号。原表仍以 `task_id` 为唯一键。不同项目发生编号冲突时，保留先登记的项目并提示冲突。原项目路径和持有者标识超过列宽时，镜像使用可读前缀加完整值的摘要。

启用 `task_claim` 后，数据库会记录认领和续期，主动释放对应 `RELEASED`。启用 `task_done` 后，完成日志保留能核对的开始时间。迟到的记录会核对项目、持有者和开始时间，同一秒的多次交接还会使用本轮之前的持有者标识。旧队列缺少交接依据时会保留在任者。新建的任务补传记录不携带租约凭据。当前任务归属与截止时间以项目中的有效租约为准。

遇到 `db_health.json` 检查失败时，先保留原文件。检查是否有程序长期占用文件、当前用户是否具备读取权限、JSON 是否为无重复键的对象。状态无法读取时，自检返回非零，更新计数会保留原件。Windows 短时占用时会有限重试。状态诊断只展示已识别的计数、时间、错误类型和补传条数。

首次初始化或为旧 MySQL 增补回执表时运行 `python scripts/db_sync.py --init-db`，再复查状态。该操作需要相应建表权限。`db_replay_receipts` 在同一个事务中记录补传事件的摘要。若数据库已提交而本地队列尚未更新，下次补传可识别同一事件。队列提交后释放对应回执。旧 MySQL 暂无此表时会显示兼容提示，重试仍可能重复写入。SQLite 使用写连接时会自动补齐表。

- 任务状态和完成日志同时提交。技能台账与参考文献按批次提交，途中失败会回滚。
- 参考文献导入接受 UTF-8 JSON 数组、含 `references` 数组的 JSON 对象，或 Python 文件中直接赋值的 `references`、`references_100` 等静态字符串数组。导入不会执行文件中的 Python 代码。动态生成的条目请先导出为 JSON。
- `--flush-spool` 会写数据库。请先核对目标实例、待补传数和错误信息。队列损坏时保留原始文件并核查，参考文献来源被修改时重新审阅。暂存文件可能包含原始业务参数，禁止公开。
- `--cleanup-traces` 仅接受正整数天数，会删除期限外的工具执行记录。使用前核对保留期和备份。

离线回归默认使用 SQLite。可在已初始化、与日常业务隔离的空白测试库运行 `python scripts/_test_failover.py --live-mysql`。该测试用专用环境变量 `AUTO_SKILLS_TEST_MYSQL_HOST`、`AUTO_SKILLS_TEST_MYSQL_USER`、`AUTO_SKILLS_TEST_MYSQL_PASSWORD`、`AUTO_SKILLS_TEST_MYSQL_DATABASE` 和可选的 `AUTO_SKILLS_TEST_MYSQL_PORT`。请通过测试环境提供凭据。它会写入并清理本轮测试标记，禁止指向工作数据库。

## 首次写入时中断

只有在目标仍不存在时才会发布新建的知识条目、决定标记和本地索引。Windows 使用 [os.rename](https://docs.python.org/3/library/os.html#os.rename)，Linux 优先使用 [renameat2](https://man7.org/linux/man-pages/man2/rename.2.html)，macOS 优先使用 [RENAME_EXCL](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/sys/stdio.h)。支持这些操作时，发布和移走临时名称在同一步完成。

旧系统或文件系统缺少对应能力时，兼容路径会先创建硬链接，再移走临时名称。若刚好在两步间强制结束进程，工具将拒绝把仍有多个链接的文件当作独立记录。保留相关文件并核对路径和备份，确认来源后再恢复。不要批量删除未知链接。

## 发布本机快照

Windows 上如果独立副本复制长时间无响应，先核对工作目录、`TEMP` 和 `TMP` 的路径长度。可在本次终端中使用较短的普通本机目录后重试。保留尚未核实的恢复记录和旧快照。

用 `--check-deploy` 查看哪些客户端已连接、哪些仍缺失。预演后确认目标，再执行更新。首次安装时只连接自己需要的宿主。

```sh
python scripts/wizard_setup.py --check-deploy
python scripts/wizard_setup.py --deploy --dry-run
python scripts/wizard_setup.py --deploy
python scripts/wizard_setup.py --check-deploy
```

需要保留上一个共享快照时，可以先预演，再执行下面的更新。`--mode link` 只处理链接入口。`--keep-previous` 仅适用于 `--deploy` 重建共享快照，不能用于 `--mode copy`。没有旧快照时不会额外创建一份。

```sh
python scripts/wizard_setup.py --deploy --mode link --keep-previous --dry-run
python scripts/wizard_setup.py --deploy --mode link --keep-previous
python scripts/wizard_setup.py --check-deploy
```

更新成功后，上一份快照留在 `.dist/.snapshot.previous-<标识>`，命令会打印目录名。新旧目录仍共用源码下的私有区，旧凭据文件也可能使用硬链接。升级前请独立备份本机配置和私有区，更新后核验配置及各客户端的版本。不要将旧快照打包上传，也不要直接替换管理记录。

首次接入可以指定目标。第一条命令预演 Codex 和 Gemini 的链接，第二条检查目标的当前状态。实际接入前核对每一项，再决定是否去掉 `--dry-run`。

```sh
python scripts/wizard_setup.py --link --agent codex --agent gemini --dry-run
python scripts/wizard_setup.py --check-deploy --agent codex --agent gemini
```

`--agent` 可重复，适用于 `--link`、`--unlink`、`--connect-agents` 和 `--check-deploy`。`--unlink` 将链接入口转为独立副本。`--connect-agents` 可为尚未连接的宿主建立副本，保留已有的正确链接。`--deploy` 更新所有现有入口，不能用 `--agent` 缩小范围。定向建立链接时，共享快照的重建也会影响已经链接的入口。

链接模式下，多个入口指向同一份 `.dist/snapshot`。更新先准备候选并验证内容，再切换快照。独立副本模式适用于不支持目录链接的客户端。命令行显示“未部署”表示尚未连接，“链接快照”或“同步”表示当前检查通过。看到“陈旧”“链接失效”或“含凭据”时，请处理后再次检查。集成方可从 `check_deployment()` 读取对应的 `missing`、`linked`、`ok`、`stale`、`broken`、`leaked` 状态和 `record_issues`。用各实际入口的 `scripts/auto_router.py --version` 跟源码对照，确保运行的确实是新版本。

看到“部署记录不符”时，先保留本机改动。核对共享快照、物理副本或客户端链接的记录是否与实际入口相符。先从源码目录用 `--check-deploy` 确认影响范围。快照或副本异常时可预演 `--deploy --dry-run`，确认后重新部署并复核。若只有链接记录不符，先退出对应客户端，确认该链接指向正确的 `.dist/snapshot`。将该客户端入口旁的 `.auto-skills.autoskills.json` 移到技能目录之外备份，保留原链接，再定向检查该入口。无需手工编辑目录标识或摘要。

Windows 上，客户端若长期占用快照文件，切换可能暂时失败。可以在保存工作后关闭占用进程，再从源码目录重试。换目录的瞬间有可能短暂找不到入口。稍后从同一入口重试只读查询，用 `--check-deploy` 确认实际版本。若中断的是写操作，先核对已有结果，避免重复执行。

若更新后提示旧副本凭据清理失败，命令会返回非零。新入口此时可能已生效。先运行 `python scripts/wizard_setup.py --check-deploy` 和实际入口的版本检查，再在本机核对提示中的备份，按访问权限和备份要求妥善处理。不要公开备份内容或直接覆盖当前入口。

### 独立副本和本机配置

优先从最初的源码目录维护部署。共享链接会指向同一快照。独立副本不能当作源目录去更新其他客户端。如果确需单独运行，在该副本的 `.evolution/config.yaml` 中合并 `is_configured: true` 和 `database: {enabled: false}`，也可以选择该副本内的 SQLite 文件。正式派发后检查结果是否带 `preview` 或 `warning_code`。独立副本的路由只做本机登记，自动同步关闭。

向导会保留含有独立私有区的副本。需要更新这类副本时，请保存工作并退出对应客户端。

1. 核对目标确实是独立目录。把整个旧副本和旁边的 `.auto-skills.autoskills.json` 一起移到同一磁盘、技能目录之外的备份位置，保留原目录结构。切勿按这一步处理共享链接。
2. 从源码目录预演 `python scripts/wizard_setup.py --connect-agents --agent codex --dry-run`。将 `codex` 换成实际客户端名称。确认目标后去掉 `--dry-run`，再用 `--check-deploy --agent codex` 核对。
3. 确认新目录是独立副本后，恢复已备份的本机 `.evolution`，复核其他自定义文件。不要覆盖新版本的脚本。
4. 如果恢复失败，先将新副本和新记录一起另存，再把原目录和原记录一起放回。保留备份直到新入口验证完成。

## 恢复

- **更新前检查失败**。保留当前部署，从日志定位问题。在新副本中复现，不要用失败的目录覆盖可用版本。
- **发布过程中断**。保留部署恢复记录和旧快照。先核对实际源码位置与链接目标，再从同一源码目录运行 `python scripts/wizard_setup.py --deploy`。若链接指向正在恢复的共享快照，`--auto`、`--connect-agents` 和相关预演会暂时拒绝切换。保留该链接，恢复后再运行 `--check-deploy`。若提示记录不匹配，暂停写入并核对备份。
- **需要回退代码**。恢复已验证的旧源码或备份，保留当前用户改动和独立私有区。确保任务脚本版本与仍在使用的租约兼容，再重新生成快照并验证每个入口。
- **数据库或索引异常**。先使用 `db_sync.py --doctor` 或 `knowledge_base.py vector-status --project demo` 查看状态。保留原文件，按需要恢复备份或在独立路径重建索引。不要把待补传队列当作临时文件清除。

恢复结束后再决定是否启用自动推送。若仅为本次操作设置了临时环境变量，在同一终端恢复它原先的值。
