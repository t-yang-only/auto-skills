# NM-Skills 任务协同

多个客户端在同一个项目目录工作时，可以用 NM-Skills 认领任务、声明正在修改的文件，并把交接结果写入项目台账。每个客户端都需要使用同一个工作目录。不同克隆和不同 worktree 各有自己的任务锁。

建议使用 Python 3.10 或更新版本。以下命令从 auto-skills 仓库根目录运行，假设已有项目 `../my-project`。请先换成实际的项目目录。系统只提供 `python3` 时，替换命令中的 `python`。从仓库根目录也可以通过 `tools/nm-skills/scripts/nm_register.py` 转发到相同实现。

## 开始之前

```sh
python scripts/nm_register.py board --root ../my-project
python scripts/nm_register.py check-file --root ../my-project --files auth.py
```

检查只反映当时的占用状态。`check-file` 返回 0 后仍要认领，返回 1 表示有冲突，返回 4 表示无法确认，请先核对项目路径、任务锁和文件权限。查询不会在空项目中创建台账。项目路径拼错时先修正 `--root`。

## 认领、续期和收尾

以下示例适用于 Bash。PowerShell 用法见[分步操作](SKILL.md#powershell)。每个任务使用一个终端会话。租约标识只保存在当前会话，不要粘贴到提交消息或共享日志。

```bash
project='../my-project'
task_id='TASK-AUTH-01'
lease=''
if claim=$(python scripts/nm_register.py claim --root "$project" --task-id "$task_id" \
  --task '整理认证逻辑' --client CODE --files auth.py --json); then
  lease=$(python -X utf8 -c 'import json,sys; print(json.load(sys.stdin)["lease_id"])' <<<"$claim")
else
  printf '%s\n' "$claim" >&2
fi
unset claim
[[ -n "$lease" ]] && printf '已认领 %s\n' "$task_id"
```

看到“已认领”后再开始修改。默认租期 45 分钟。需要更多时间时，在到期前延长 30 分钟。

```bash
python scripts/nm_register.py renew --root "$project" --task-id "$task_id" \
  --lease "${lease:?请先认领任务}" --extend 30
```

完成并验证后，记录工作结果并解除占用。

```bash
python scripts/nm_register.py done --root "$project" --task-id "$task_id" \
  --lease "${lease:?请先认领任务}" --changes '已整理认证逻辑并通过测试' && unset lease
```

任务尚未完成而需要交接时，先停止修改，跳过上面的 `done`，运行以下命令。接手者确认已释放后再认领。

```bash
python scripts/nm_register.py release --root "$project" --task-id "$task_id" \
  --lease "${lease:?请先认领任务}" --reason '等待接口确认' && unset lease
```

## 九个子命令

| 子命令 | 用途 | 常用参数 |
|---|---|---|
| `claim` | 认领任务，成功后保存 `task_id` 和 `lease_id` | `--task`、`--task-id`、`--client`、`--files`、`--ttl`、`--json`，续领加 `--lease` |
| `board` | 查看当前任务锁，按需刷新已有看板 | `--refresh` |
| `check-file` | 检查文件占用 | `--files`，多个文件用英文逗号分隔 |
| `renew` | 从原截止时间起延长租期 | `--task-id`、`--lease`、`--extend` |
| `done` | 登记结果并解除占用 | `--task-id`、`--lease`、`--changes`、`--api`、`--files` |
| `release` | 释放任务。已无锁时重复执行也会成功 | `--task-id`、`--lease`、`--reason` |
| `gc` | 清理可确认已过期的任务锁 | `--root` |
| `whoami` | 查看当前工程及活跃任务 | `--root` |
| `log` | 查看最近的工作登记 | `--limit`，默认 15 行 |

所有子命令都可使用 `--root`。省略时使用当前工作目录。`--ttl` 和 `--extend` 接受 1 到 10080 的整数分钟。认领或续期失败时暂停修改，用 `board` 核对状态。旧锁迁移与强制接管见[租约规则](SKILL.md#租约规则)。

## 台账与配置

首次认领时，程序在项目根目录建立 `agent_word/`。建议把它加入项目的 `.gitignore`。文件被其他程序占用或有人正在手工修改时，暂停写入，按[中断恢复说明](SKILL.md#中断恢复)核对后重试。

| 位置 | 用途 |
|---|---|
| `.locks/` | 保存任务锁和中断恢复记录。请勿手动清空 |
| `任务认领表.md` | 根据任务锁生成的看板 |
| `工作登记表.md` | 记录每一轮工作。各客户端标签分别分配递增编号 |
| `工作日志.md` | 保存完成说明，包括 API 变更和修改的文件 |
| `技能建议.md` | 汇总任务中用过的技能、MCP 和工具 |
| `API变更.md`、`文件清单.md` | 预留给项目补充记录 |

`nm_skills.always_enable_project_ledger` 控制路由器是否默认加入协同步骤。`auto_claim_before_edit`、`auto_check_file_conflicts` 和 `auto_clean_stale_locks` 是协作偏好。设置它们不会自动执行这些命令。实际占用和交接以项目里的任务锁为准。

[MIT 许可证](LICENSE)
