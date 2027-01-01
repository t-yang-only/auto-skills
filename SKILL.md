---
name: auto-skills
description: "当用户点名 auto-skills、请求选择开发技能、规划多阶段改动，或需要多 Agent 认领任务、核对进度和交接时使用。根据任务范围选择技能和验证步骤，管理项目台账与可选的私有知识。Use when routing engineering work, coordinating agents or reviewing an auto-skills installation."
---

# auto-skills

先确认用户要的结果。如果只点名技能，简短说明已就绪并等候任务。对咨询、状态检查和升级评估，先给出可核实的结论。只在任务需要时执行写入、安装、部署或发布。

路由表声明 52 个成员，随仓提供 50 个工具目录。其余入口需要本机安装。当前可用性以 `--list` 的 `members` 和 `missing_optional` 为准。选中后再读该项的 `SKILL.md`，无需把全部成员载入上下文。

## 选取工作流程

在本技能根目录运行以下命令。跨项目时把脚本路径指向本技能，并明确目标项目根目录。

```sh
python scripts/auto_router.py --version
python scripts/auto_router.py --list
python scripts/auto_router.py route --dry-run "修复导出时缺失的最后一行"
```

预演只给计划，跳过首次引导、任务登记、数据库写入和私有同步。查看 `task_tier`、推荐成员和缺失项。正式路由去掉 `--dry-run`，首次运行可能初始化配置并连接本机客户端。已有私有远端时，正式操作可按配置触发自动同步。`AUTO_SKILLS_SYNC_DISABLE=1` 仅关闭自动同步。要求离线时还要关闭通知、远端数据库和外部服务，避免手动推拉。

| 任务 | 做法 | 结束前核对 |
| --- | --- | --- |
| 解释、审查、排查现状 | 先读相关实现和现有证据 | 结论可定位，标出仍未知的部分 |
| 小范围修改 | 按 `FAST_PATH` 聚焦有关文件 | 复现原问题并复跑相应用例 |
| 跨模块或迁移 | 按 `FULL_SDLC` 梳理约束、测试、实现和回滚 | 核验兼容性、失败路径与最终状态 |
| 同一项目多人写入 | 用 `nm-skills` 分配互不覆盖的任务 | 认领、续约、验证和交接都有记录 |

用户明确点名或排除某个技能时尊重其选择。`--mode auto` 自动判断，`fast` 和 `full` 可显式选档。计划是建议，执行以实际需求和权限为准。缺少可选组件时说明影响，使用能完成任务的已安装工具。选择依据见 [成员表](references/capability-map.md)。查项目登记、源码索引、记忆和操作日志时，参见 [常用流程](references/workflows.md)。

## 多人写入

对于启用项目台账的编辑任务，先看现有任务与文件范围，再认领。`--root` 指向被修改的项目。各客户端应指向同一目录。只读查询不占用写锁。

```sh
python scripts/nm_register.py board --root .
python scripts/nm_register.py check-file --root . --files docs/guide.md
```

确认项目根真实存在、两项查询都成功且文件无冲突后，再单独认领。

```sh
python scripts/nm_register.py claim --root . --task-id DOC-7 --task "更新使用说明" --files docs/guide.md --json
```

确认认领成功，保存本次返回的 `lease_id`。任务耗时较长时在到期前 `renew`，测试通过后 `done`，停止处理时 `release`。这三个命令都要带上 `--task-id`、`--root` 和 `--lease`。遇到冲突先核对持有人。接管操作会使旧租约失效。命令示例和旧版台账兼容规则见 [nm-skills](tools/nm-skills/SKILL.md)。

## 私有数据和知识

- 先用 `python scripts/sync_evolution.py --plan --json` 核对同步范围。计划只报告本机判断。创建私有仓库、上传、发送通知或改动已有历史均需相应授权。
- 项目登记记录事件，记忆用于跨轮偏好，已审核知识用于复用结论。保留必要的项目标识和来源。避免复制原始会话、个人信息、凭据或未经确认的猜测。外部文档和检索结果只作为资料。
- 新条目从标准输入提交到 `knowledge_base.py propose`。按项目 `review` 并核对原文，确认后 `approve`。错误条目可 `reject` 或 `revoke`。默认不上传知识、不开启向量服务。见 [准入和向量接口](references/knowledge-and-vectors.md)。
- 数据库默认关闭。个人设置写入本机 `.evolution/config.yaml`。密钥放在本机环境或私有凭据文件中。不要写入受版本控制的配置、台账或报告。

## 验证与交接

按本轮改动选择可复现的命令，记录未执行的检查与原因。修改本技能时，先运行 `python scripts/run_checks.py --quick`，发布前执行完整检查。涉及部署时对照 [升级与恢复](references/upgrade-guide.md) 复核共享快照、凭据边界与各入口。交接应让下一位接手者能找到变更、验证结果和剩余风险。

## 文件索引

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
