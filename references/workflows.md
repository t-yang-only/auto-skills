# 从接手项目到复用经验

下面用“修复导出结果缺一行”串起几类常用操作。命令从 auto-skills 源码根目录运行。把 `../my-project`、`demo`、`PROJECT_ID` 和示例路径替换为自己的项目和目录。`python -B` 用于避免生成字节码缓存。涉及项目资料的输出只在授权的终端查看。

## 1. 确认这次要做什么

先预览一次自动选择。也可以传入 `fast` 或 `full` 比较不同规模下会安排哪些技能。

```sh
python -B scripts/auto_router.py --list
python -B scripts/auto_router.py route --mode auto --dry-run "修复导出结果缺少最后一行"
python -B scripts/auto_router.py route --mode fast --dry-run "补一条导出回归测试"
python -B scripts/auto_router.py route --mode full --dry-run "重新设计跨模块的导出流程"
```

查看 `task_tier` 和选出的成员。若清单缺少某个可选项，先核对 [成员表](capability-map.md) 及所需程序。预览不会替你运行技能，执行时按需读取相应的 `SKILL.md`。正式路由可能触发首次配置、项目登记和同步。收到 `preview: true` 时先处理 `recovery_hint` 中的提示。

如果要查询的文字本身以选项开头，请把命令选项写在 `--` 之前。例如 `python -B scripts/auto_router.py route --dry-run -- --list` 会把 `--list` 当作文字交给路由。

要让多个助手分工，写明各自能独立处理的任务。例如“让两个助手分别补导出测试和更新说明”。“排查并发导出请求报错”描述的是程序问题，单凭“并发”一词不会要求拆分工作。预览里推荐了并行协作技能，也需要先确认当前宿主能启动助手，划清可改动的文件和最终负责合并的人。

## 2. 接手已有项目

项目登记库可以从项目名或关键词查到项目标识。`show` 需要有对应的项目记录。首次使用时列表为空属于正常情况。

```sh
python -B scripts/project_registry.py list --limit 10 --json
python -B scripts/project_registry.py find "导出" --limit 5 --json
python -B scripts/project_registry.py show --pid PROJECT_ID
python -B scripts/project_registry.py doctor
```

`doctor` 默认只读。如果需要确认实际写入权限，显式运行 `python -B scripts/project_registry.py doctor --probe-write`，它会创建并清理独占的临时文件。

### 对照当前分支和功能登记

在技能源码目录中运行下列命令，将示例路径换成实际项目。第一条命令列出当前工作树和最近的登记记录。第二条只筛选任务 `EXP-7` 的历史，当前状态仍取自 `--project` 指向的目录。

```sh
python -B scripts/project_registry.py branch-status --project ../my-project
python -B scripts/project_registry.py branch-status --project ../my-project --task-id EXP-7 --limit 10 --json
```

开启登记后，实际派发、认领、完成、释放或手动登记事件会记录当时的分支和短提交号。分支状态取自目标工作树，包含冲突、暂存、未暂存和未跟踪文件标志。新字段不保存文件名、差异正文或上游名称。普通编辑、切换分支和 `--dry-run` 不会自动生成事件。项目中未被 Git 忽略的台账文件也会计入改动。

- `current` 显示查询时的状态。`history` 按时间返回最近 1 至 50 条匹配事件，默认 10 条。同一远端的其他工作树可能共享登记历史，任务认领未成功时 `claimed` 为 `false`。
- `checkout` 区分普通分支、分离 HEAD、尚无提交、非 Git 目录和未知状态。旧记录没有工作区信息时显示未知。旧版把分支名重复写到提交号字段时，查询会省略不可靠的提交号，原记录保持不变。分支名或任务编号含有个人信息、疑似凭据或非常规字符时隐去名称。
- `tracking=cached` 时，`ahead` 和 `behind` 仅相对本地上游引用计算。查询不联网，`remote_checked` 为 `false`。显示零差异不能确认最新远端状态，私有库同步回执也不能证明业务代码已推送或 PR 已合并。
- 查询只读，不创建项目登记。历史损坏时命令保留当前工作树结果，返回非零退出码和 `history-unavailable`，应先核对登记文件再重试。

读取摘要后，回到项目本身核对分支、文件和未完成任务。项目登记库用于找回背景，任务看板负责协调当前的修改范围。多人协作前看 [认领与续约](../tools/nm-skills/SKILL.md)。

```sh
python -B scripts/nm_register.py board --root ../my-project
python -B scripts/nm_register.py check-file --root ../my-project --files src/export.py
```

### 项目较大时先看源码范围

项目认知索引（AOCI）记录代码对象、它们之间的关系、对外接口和容易忽略的约束。完整路由的自动提示只读取足以判断是否达标的有效源码，显示已经核实的下界。`probe` 会给出扫描方式、整个项目的源码规模和是否建议建索引。`status` 可核对各卷是否存在。`aoci_inventory.py` 是内部扫描模块，命令行入口在 `auto_router.py aoci`。

```sh
python -B scripts/auto_router.py aoci probe --root ../my-project --json
python -B scripts/auto_router.py aoci status --root ../my-project --json
```

`eligible` 表示达到配置的规模阈值，`below_threshold` 表示未达到，`unknown` 表示缺少可靠的判断依据。需要创建索引时再执行下面一组命令。`init` 会在目标项目写入缺少的索引文件。`draft` 默认把候选内容打印到终端，逐项核实后再写入正式卷。`verify` 逐条检查本地卷格式，不判定业务描述是否正确，也不代表通过了外部治理工具的校验。`draft --output` 只接受新文件，禁止直接覆盖正式卷。若 Git 无法列出项目文件，请先排查工作树和依赖。探测不会转而遍历 Git 已忽略的文件。

```sh
python -B scripts/auto_router.py aoci init --root ../my-project
python -B scripts/auto_router.py aoci draft --root ../my-project
python -B scripts/auto_router.py aoci verify --root ../my-project --json
```

## 3. 查资料，决定哪些内容值得保留

### 搜索本地笔记

先给已有目录起一个容易辨认的名字。下面的 `add` 和 `use` 会修改本机的知识库登记信息。目录应当已存在，Windows 上可以把绝对路径换成自己的盘符路径。

```sh
python -B scripts/knowledge_base.py add handbook "/path/to/notes" --type markdown --readonly
python -B scripts/knowledge_base.py use handbook
python -B scripts/auto_router.py kb status
python -B scripts/auto_router.py kb files --kb handbook --limit 10
python -B scripts/auto_router.py kb search "导出" --kb handbook --limit 5
```

`search` 在所选库中按字面匹配。默认库失效时先用 `kb list` 查看登记，再显式指定 `--kb` 或重新设置默认库。`--readonly` 是登记标记，访问权限仍由文件系统决定。`knowledge_base.py remove handbook` 只删除登记项，保留原目录。

使用 Obsidian 时可以先运行 `python -B scripts/obsidian_bridge.py --status`。探测、配置、导入和导出都有可能改动本机状态或外部资料，执行前先核对目标。登记一个目录不会自动导入笔记，也不会开启在线连接。

### 记录需要跨会话保留的事

先检查记忆目录、绑定和同步选项。`inject` 输出一段供会话选用的上下文，字符预算用于控制长度。选择需要的片段之前应核实项目和分支。

```sh
python -B scripts/agent_memory.py status
python -B scripts/agent_memory.py projects
python -B scripts/agent_memory.py read key --project ../my-project --tail 10
python -B scripts/agent_memory.py inject --project ../my-project --budget 2000
```

只有明确需要保留项目约定时才追加记忆。以下示例会写入项目记忆，若已启用记忆同步也可能触发推送。命令行文本可能存入终端历史，请勿写入个人信息或密钥。

```sh
python -B scripts/agent_memory.py append key --project ../my-project --text "导出回归必须覆盖单行文件"
python -B scripts/agent_memory.py search "导出" --scope key
```

适合复用的结论还应保留来源、审核状态和撤回途径。按 [私有知识与向量接口](knowledge-and-vectors.md) 提交候选，在同一项目复核后批准。即使开启了知识同步，草稿、审核记录和本机向量索引仍留在本机。

## 4. 查看使用情况与操作记录

```sh
python -B scripts/auto_router.py usage --days 30 --top 10 --json
python -B scripts/auto_router.py journal --stats
python -B scripts/auto_router.py journal --tail 10
python -B scripts/auto_router.py journal --grep "导出"
```

`usage` 汇总内部技能的派发记录。日志可用来确认发生过哪些操作。查阅或分享日志时注意区分本机笔记和可同步的结构化记录。

若已经启用数据库并积累工具执行记录，可以按问题检索经验，或查看最近 30 天的高频工具。数据库默认关闭。下列查询只使用已配置的数据源，首次接入与补传规则见 [升级指南](upgrade-guide.md)。

```sh
python -B scripts/auto_router.py experience "导出末行" --limit 5
python -B scripts/auto_router.py experience --top-tools
```

## 5. 纳管新技能和检查同步范围

给项目补一项工具之前，先核对已有成员和上次操作是否中断。示例目录中应有可用的 `SKILL.md`。编写新技能时可以从 [模板](../template/SKILL.template.md) 开始，复制到新目录并改名为 `SKILL.md`，填写名称、触发条件和完成判据。模板使用单独的文件名，避免客户端把占位名称列为可调用技能。预演后再决定是否纳管。

```sh
python -B scripts/auto_router.py install-skill --list
python -B scripts/auto_router.py install-skill --status
python -B scripts/auto_router.py install-skill --add ../export-check --target custom --dry-run
```

每次调用只选一种操作。不要把列表、扫描、安装和卸载混在同一条命令中。`--scan` 会检查两类工具，不接受 `--target`。

若提示与内置成员同名，路由会优先使用内置成员。可以在预演时加 `--name export-check-local` 确认新名称。若设置了 `evolution_vault.custom_skills_dir`，请先核对列出的技能是否来自预期目录。只有默认的 `.evolution/custom_skills/` 才按私有技能规则参与自动同步。其他目录的维护范围见[升级指南](upgrade-guide.md)。

`custom` 面向本机私有扩展。`public` 会改动公共工具区，需要代码审查。正式纳管前检查技能的来源、使用许可、文件清单和会执行的命令。`--no-push` 可抑制本次私有技能纳管触发的推送。卸载会删目录，先用 `--remove 名称 --dry-run` 核实。若状态提示操作中断，请保留事务记录和备份。

### 核查私有库

```sh
python -B scripts/private_repo.py status
python -B scripts/sync_evolution.py --plan --json
python -B scripts/sync_evolution.py --explain config.yaml --json
```

没有远端也能在本机使用。首次建库前可以执行 `python -B scripts/private_repo.py init --dry-run` 查看计划。真实建库需要明确同意，还会使用 Git 和 GitHub CLI。已绑定时先检查计划中的排除项、暂存区和待推送历史，核对远端可见性后再同步。筛选只影响后续自动操作。已进入历史的资料需要单独处理。

### 核查消息渠道

`python -B scripts/notify_push.py --config-list` 只显示渠道设置情况。检查目的地、启用状态和内容是否适合接收者。`--test` 会真的发消息，直接运行脚本也可能发送。若只需本地验证，使用 [隔离回归](upgrade-guide.md) 中的通知替身。
