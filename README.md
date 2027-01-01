<div align="center">

# auto-skills

<picture>
  <source type="image/webp" srcset="assets/hero.webp">
  <source type="image/png" srcset="assets/hero.png">
  <img src="assets/hero.svg" width="608" alt="三个编程终端共用一张任务看板，分头修改并汇总验证结果">
</picture>

**让多个编程助手共用一张任务看板。**<br>
先预览该用哪些技能，再认领文件、验证结果、交给下一位接手。

[快速开始](#快速开始) · [常用流程](references/workflows.md) · [协作](#在同一个项目里协作) · [私有库](#哪些数据会进入私有库) · [知识与向量](references/knowledge-and-vectors.md) · [升级与恢复](references/upgrade-guide.md)

</div>

## 快速开始

安装依赖后，下面最后三条查询可以在首次配置之前运行。它们不会启动安装向导、创建任务或推送私有库。建议在 Python 3.10 或更新版本的独立环境中安装依赖。

```sh
git clone https://github.com/t-yang-only/auto-skills.git
cd auto-skills
python -m pip install -r requirements.txt
python scripts/auto_router.py --version
python scripts/auto_router.py --list
python scripts/auto_router.py route --dry-run "给导出功能补一条回归测试"
```

预演返回 JSON。先看 `task_tier`，再看计划中选了哪些技能。小改动通常走 `FAST_PATH`，跨模块设计和重构通常走 `FULL_SDLC`。`--mode fast` 或 `--mode full` 可以覆盖自动判断。正式派发时去掉 `--dry-run`，首次执行可能初始化本机配置并连接已安装的客户端。

![从需求到验证的工作流程](assets/workflow.svg)

### 哪些技能可用

路由表声明 52 个成员，随仓提供 50 个工具目录。两个可选成员从本机技能根解析。部分入口另需外部程序或运行包，例如 `100x` 系列。公共仓库不会自动下载这些组件。详见 [成员表](references/capability-map.md)。

| `--list` 的字段 | 含义 |
| --- | --- |
| `declared_count` | 路由表里声明的成员数 |
| `bundled_count` | 随仓分发的工具目录数 |
| `optional_count` 和 `missing_optional` | 可选成员总数与当前缺少的名称 |
| `custom_count` | 本机私有扩展数 |
| `installed_count` | 可以定位技能说明的成员数，依赖是否就绪需另查 |

旧字段 `total_bundled_members` 继续保留。集成方应按用途选用上表中的字段，避免混淆声明数量与本机安装状态。

## 在同一个项目里协作

每个客户端都向目标项目的 `agent_word/` 登记工作。请让各客户端指向同一项目根。修改前先核对范围，再认领一个稳定的任务编号。示例从 auto-skills 根目录执行，把 `../my-project` 换成实际路径。

```sh
python scripts/nm_register.py board --root ../my-project
python scripts/nm_register.py check-file --root ../my-project --files src/export.py
```

确认目标项目目录已存在，且以上两条命令成功、文件范围无冲突后，再单独认领。旧版可能为拼错的根目录创建新项目台账。如果认领失败，请先核对错误，不要沿用上一次的租约。

```sh
python scripts/nm_register.py claim --root ../my-project --task-id EXPORT-7 --task "修复导出末行" --files src/export.py --json
```

认领成功后保存本次 `lease_id`。后续命令中的 `LEASE_ID` 代表该值。长任务在到期前续期，验证完成后登记结果。放弃任务时使用 `release`。

```sh
python scripts/nm_register.py renew --root ../my-project --task-id EXPORT-7 --lease LEASE_ID --extend 30
```

完成工作、核对变更和验证结果后，替换下面的示例说明并单独登记。

```sh
python scripts/nm_register.py done --root ../my-project --task-id EXPORT-7 --lease LEASE_ID --changes "已修复并通过导出回归"
```

其他客户端应使用不同的任务编号和文件范围。台账用于协调操作，不会拦截编辑器直接写文件。完整 PowerShell、Bash 示例和租约兼容规则见 [nm-skills](tools/nm-skills/SKILL.md)。

## 哪些数据会进入私有库

`.evolution/` 保存本机状态，独立于公共代码仓库。未绑定私有远端时可本地使用。先看同步计划，尤其是从旧版升级或已有未推送提交时。

```sh
python scripts/sync_evolution.py --plan --json
python scripts/auto_router.py sync-private --status
python scripts/sync_evolution.py --explain config.yaml --json
```

计划只读，按本机现有 Git 引用判断，不执行远端更新。`--explain` 接受私有库内的相对路径，可以用来查明某个文件为何被选中或排除。若要暂时关闭自动推送，设置环境变量 `AUTO_SKILLS_SYNC_DISABLE=1`。长期选项写在本机 `.evolution/config.yaml`，可参考 [配置范本](config/config.example.yaml)。

| 数据 | 默认处理 |
| --- | --- |
| 私有库说明、指定的自建技能和用户偏好 | 在允许的路径中逐项核验内容 |
| 项目登记、格式受限的操作事件、使用统计 | 分别由 `sync_registry`、`sync_journal`、`sync_stats` 控制 |
| 共享记忆 | 遵循记忆层的 `sync.enabled` 设置 |
| 交接文档与审核通过的知识 | 需分别打开 `private_sync.sync_handoffs` 和 `knowledge.sync_approved` |
| 配置、凭据、原始输入、个人笔记、旧混合日志、草稿、数据库、向量、缓存 | 排除在自动提交之外 |

已有私有远端时，`private_sync.auto_push` 默认延续自动同步。手动暂存的内容由用户处理。旧提交中已有的敏感内容仍保留在历史里，新的筛选规则不能使它们消失。出现风险时先暂停推送，核对已跟踪路径和待推送历史。

### 从本地笔记到知识条目

`knowledge_base.py` 管理本机 Markdown 文件夹，也能维护按项目审核的独立知识条目。登记一个目录不会把里面的笔记全部提交或向量化。

```sh
python scripts/auto_router.py kb list
python scripts/auto_router.py kb audit --project demo --json
python scripts/auto_router.py kb review --project demo --state approved
python scripts/auto_router.py kb vector-status --project demo --json
python scripts/knowledge_base.py vector-prune --project demo --json
```

提交一条候选结论、复核来源、批准或撤回的完整流程见 [知识准入与向量接口](references/knowledge-and-vectors.md)。`vector-prune` 默认只预览失效向量。向量库和嵌入模型由调用方显式接入。默认只做本地文本检索。

## 配置与运维

从项目接手、查阅本地笔记、记录项目约定到纳管新技能，参见 [常用流程与命令](references/workflows.md)。

- **数据库**默认关闭。可选 SQLite 或 MySQL。`python scripts/db_sync.py --doctor` 检查状态。用 `python scripts/db_sync.py --sync-skills --dry-run` 预览台账范围。自动路由默认只记录摘要，私有技能默认不进数据库。任务登记与显式追踪仍可能包含业务文本，请核对保存范围和留存周期。
- **客户端**共用快照或独立副本。`python scripts/wizard_setup.py --check-deploy` 检查入口和版本差异。`--deploy` 会更新部署，使用前请看 [升级与恢复](references/upgrade-guide.md)。
- **项目交接**可用 `python scripts/project_registry.py list` 查看登记，`python scripts/agent_memory.py status` 核对记忆配置。私有资料仅在授权范围内使用。
- **通知**按本机渠道和设置发送。测试使用替身，无需配置真实渠道。个人配置和密钥应在每台机器单独设置。

## 运行检查

```sh
python -m pip install markdown-it-py
python scripts/run_checks.py --list
python scripts/run_checks.py --quick
python scripts/run_checks.py --jobs 3
python scripts/sync_skill_counts.py --check
```

离线检查在临时副本中运行，使用临时 HOME、SQLite 和本地 Git 仓库。`--suite` 可重复，`--json` 输出结构化摘要。完整 Markdown 对拍需要 `markdown-it-py`。退出码 0 表示所选套件全部通过，1 表示有失败，3 表示有套件未执行。常见升级问题、隔离测试与回退步骤见 [维护指南](references/upgrade-guide.md)。

## 文件索引

<details>
<summary>展开项目目录</summary>

```text
auto-skills/
├── scripts/
│   ├── _doc_tables.py
│   ├── agent_memory.py
│   ├── aoci_cognition.py
│   ├── aoci_inventory.py
│   ├── auto_router.py
│   ├── config_manager.py
│   ├── db_sync.py
│   ├── experience_mining.py
│   ├── git_push_notify.py
│   ├── hk_channel.py
│   ├── hk_link_live.py
│   ├── init_evolution_vault.py
│   ├── knowledge_base.py
│   ├── knowledge_entries.py
│   ├── nm_register.py
│   ├── notify_push.py
│   ├── obsidian_bridge.py
│   ├── op_journal.py
│   ├── private_repo.py
│   ├── private_sync_policy.py
│   ├── project_registry.py
│   ├── pull_persona_traits.py
│   ├── run_checks.py
│   ├── runtime_io.py
│   ├── skill_catalog.py
│   ├── skill_contract.py
│   ├── skill_usage.py
│   ├── sync_evolution.py
│   ├── sync_skill_counts.py
│   ├── tool_onboarder.py
│   ├── untrusted_text.py
│   ├── vector_store.py
│   ├── wizard_setup.py
│   ├── _test_agent_memory.py
│   ├── _test_aoci_cognition.py
│   ├── _test_auto_sync_lock.py
│   ├── _test_check_surface.py
│   ├── _test_cli_smoke.py
│   ├── _test_concurrent_claim.py
│   ├── _test_conn_reuse.py
│   ├── _test_db_disabled.py
│   ├── _test_deploy_guards.py
│   ├── _test_discovery_fallback.py
│   ├── _test_doc_tables.py
│   ├── _test_doc_tree_guards.py
│   ├── _test_exit_codes.py
│   ├── _test_failover.py
│   ├── _test_hk_channel.py
│   ├── _test_hk_link_live.py
│   ├── _test_isolation.py
│   ├── _test_knowledge_base.py
│   ├── _test_knowledge_entries.py
│   ├── _test_ledger_isolation.py
│   ├── _test_md_fuzz.py
│   ├── _test_md_parity.py
│   ├── _test_member_contract.py
│   ├── _test_mutex_guards.py
│   ├── _test_obsidian_import.py
│   ├── _test_onboarder_gate.py
│   ├── _test_op_journal.py
│   ├── _test_private_repo.py
│   ├── _test_private_sync_policy.py
│   ├── _test_project_registry.py
│   ├── _test_r12_hardening.py
│   ├── _test_registry.py
│   ├── _test_registry_redact.py
│   ├── _test_router_routes.py
│   ├── _test_run_checks.py
│   ├── _test_runtime_helpers.py
│   ├── _test_silent_failures.py
│   ├── _test_skill_usage.py
│   ├── _test_storage_integrity.py
│   ├── _test_sync_skill_counts.py
│   ├── _test_undefined_names.py
│   ├── _test_untrusted_text.py
│   └── _test_vector_store.py
├── tools/
│   ├── 100x-judge/
│   ├── 100x-solo/
│   ├── 100x/
│   ├── authorized-pentest-guard/
│   ├── brainstorming/
│   ├── caveman/
│   ├── cli-creator/
│   ├── code-review/
│   ├── codebase-onboarding/
│   ├── codex-memory-guard/
│   ├── codex-project-closeout/
│   ├── contradiction-analysis/
│   ├── diagnosing-skills/
│   ├── dispatching-parallel-agents/
│   ├── domain-modeling/
│   ├── executing-plans/
│   ├── find-skills/
│   ├── finishing-a-development-branch/
│   ├── gh-fix-ci/
│   ├── git-guardrails/
│   ├── grill-me/
│   ├── incremental-implementation/
│   ├── investigation-first/
│   ├── jupyter-notebook/
│   ├── markdown-viewer/
│   ├── memory-consolidate/
│   ├── nm-skills/
│   ├── no-negative-echo/
│   ├── playwright/
│   ├── ponytail/
│   ├── receiving-code-review/
│   ├── registry.json
│   ├── requesting-code-review/
│   ├── research/
│   ├── resolving-merge-conflicts/
│   ├── retro/
│   ├── security-best-practices/
│   ├── skill-discovery/
│   ├── skillnet/
│   ├── skills-manager-cli/
│   ├── subagent-driven-development/
│   ├── systematic-debugging/
│   ├── talk-like-girlfriend/
│   ├── team-handoff/
│   ├── test-driven-development/
│   ├── using-git-worktrees/
│   ├── using-superpowers/
│   ├── verification-before-completion/
│   ├── wizard/
│   ├── writing-for-agents/
│   └── writing-plans/
├── config/
│   ├── config.example.yaml
│   ├── config.yaml
│   └── db.password.example
├── template/
│   └── SKILL.template.md
├── references/
│   ├── AOCI认知索引升级架构计划.md
│   ├── capability-map.md
│   ├── knowledge-and-vectors.md
│   ├── upgrade-guide.md
│   └── workflows.md
├── assets/
│   ├── cover.svg
│   ├── hero.png
│   ├── hero.svg
│   ├── hero.webp
│   └── workflow.svg
├── .gitattributes
├── .gitignore
├── LICENSE
├── README.md
├── SKILL.md
├── aoci.code.txt
├── aoci.meta.txt
├── aoci.txt
└── requirements.txt
```

</details>

[MIT 许可证](LICENSE)
