---
name: nm-skills
description: "多 Agent 原子任务认领、互斥排他锁与台账协调引擎 (v2.1)。在项目根目录自动建立并维护 agent_word/。 核心解决：多 Agent 并发同步时抢跑同一任务的竞争冲突 (Race Condition)、同号序号冲突及文件覆盖。 提供原子任务认领 (claim)、租约排他锁 (Lease with TTL)、文件防撞检查 (check-file)、 状态看板 (board)、租约续期 (renew) 与完成归档 (done)。 当用户要求 NM skills、牛马技能、工作登记、Agent 台账、多 Agent 协作排他锁、防重复任务或跨客户端同步时使用。"
x-category: coordination
---

# NM-Skills 任务协同

多个客户端修改同一个项目时，在项目根目录共用 `agent_word/`。先认领，再改文件。任务完成后用 `done` 登记结果，需要交接时用 `release` 放弃占用。单人只读检查通常无需认领。

## 命令入口

在 auto-skills 目录运行 `python scripts/nm_register.py`，也可以通过 `python scripts/auto_router.py` 转发同样的子命令。转发时把 `--root` 放在子命令后面。技能内的 `tools/nm-skills/scripts/nm_register.py` 转到同一份实现。若系统只有 `python3`，请将示例中的每个 `python` 换成 `python3`。

`--root` 指向**已有的项目目录**，省略时使用当前工作目录。新项目请先创建根目录。下面的示例假设 `my-project` 和 `auto-skills` 在同一级，请先将 `../my-project` 换成实际路径。文件名相对于项目根目录，多个文件用英文逗号分隔。Windows 会将相对路径、绝对路径和大小写差异归一后检查。

## 从认领到完成

首次认领只需提供任务目标，建议同时指定稳定的任务编号和要修改的文件。两个客户端都叫 `CODE` 也需要各自的租约。不要把租约标识写到公共文档、提交消息或共享日志中。

每个任务用一个终端会话分步执行，避免覆盖其他任务的租约。认领失败就停止，先查看看板。结束时在 `done` 和 `release` 中选一个。交接时，原执行者先停止修改并确认释放成功，接手者再用同一任务编号和自己的客户端标签重新认领，保存新租约。

### PowerShell

```powershell
$project = '../my-project'
$taskId = 'TASK-AUTH-01'
$lease = $null
if (!(Test-Path -LiteralPath $project -PathType Container)) { throw '请先确认项目目录' }
$claim = python scripts/nm_register.py claim --root $project --task-id $taskId --task '整理认证逻辑' --client CODE --files 'auth.py,jwt.go' --json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or !$claim.success -or !$claim.lease_id) {
    throw "认领失败 $($claim.message)"
}
$lease = $claim.lease_id
$claim = $null
```

只在认领成功后开始工作。可以随时查看看板，并在截止前续期。续期按当前截止时间延长，默认增加 30 分钟。

```powershell
if (!$lease) { throw '请先认领任务' }
python scripts/nm_register.py board --root $project
if ($LASTEXITCODE -ne 0) { throw '无法读取看板，请先核对项目目录和台账' }
python scripts/nm_register.py renew --root $project --task-id $taskId --extend 30 --lease $lease
if ($LASTEXITCODE -ne 0) { throw '续期失败，暂停修改并核对任务状态' }
```

完成修改并验证后，写入结果并解除占用。如果省略 `--files`，默认使用认领时的文件清单。

```powershell
if (!$lease) { throw '请先认领任务' }
python scripts/nm_register.py done --root $project --task-id $taskId --lease $lease --changes '整理认证逻辑并通过单元测试' --files 'auth.py,jwt.go' --skills 'nm-skills' --tools 'python'
if ($LASTEXITCODE -ne 0) { throw '完成登记失败，请保留租约标识并检查台账' }
$lease = $null
```

如果要放弃或交接未完成的任务，确认已停止修改文件后，改用以下命令。每次认领只需选择一种收尾方式。

```powershell
if (!$lease) { throw '请先认领任务' }
python scripts/nm_register.py release --root $project --task-id $taskId --reason '等待接口确认' --lease $lease
if ($LASTEXITCODE -ne 0) { throw '释放失败，请保留租约标识并核对任务状态' }
$lease = $null
```

### Bash

```bash
project='../my-project'
task_id='TASK-AUTH-01'
lease=''
if [[ ! -d "$project" ]]; then
  printf '%s\n' '请先确认项目目录' >&2
elif claim=$(python scripts/nm_register.py claim --root "$project" --task-id "$task_id" \
  --task '整理认证逻辑' --client CODE --files 'auth.py,jwt.go' --json); then
  lease=$(python -X utf8 -c 'import json,sys; print(json.load(sys.stdin)["lease_id"])' <<<"$claim")
else
  printf '%s\n' "$claim" >&2
fi
unset claim
[[ -n "$lease" ]] && printf '已认领 %s\n' "$task_id"
```

看到“已认领”后再开始工作。长任务在截止前查看看板并续期。

```bash
python scripts/nm_register.py board --root "$project" &&
  python scripts/nm_register.py renew --root "$project" --task-id "$task_id" --extend 30 --lease "${lease:?请先认领任务}"
```

完成并验证后登记结果。

```bash
python scripts/nm_register.py done --root "$project" --task-id "$task_id" --lease "${lease:?请先认领任务}" \
  --changes '整理认证逻辑并通过单元测试' --files 'auth.py,jwt.go' && unset lease
```

未完成而需要交接时，跳过上面的 `done`，改用以下命令。

```bash
python scripts/nm_register.py release --root "$project" --task-id "$task_id" \
  --reason '等待接口确认' --lease "${lease:?请先认领任务}" && unset lease
```

## 租约规则

- 普通 `claim` 返回可读文本，其中有 `lease=<id>`。加 `--json` 后，可读取 `success`、`status`、`task_id`、`agent_id`、`expires_at`、`expires_at_ts` 和 `lease_id`。即使省略了任务编号，也要保留系统返回的 `task_id`。
- 默认租期 45 分钟。`--ttl` 和 `--extend` 均接受 1 到 10080 的整数分钟。续期、完成、释放以及同一任务的续领都要传 `--lease`。失败时停止修改，并先用 `board` 核对状态。
- 调整任务范围时，原持有者用相同的 `--task-id`、`--client` 和 `--lease` 重新运行 `claim`。显式 `--files` 会替换原清单，请列出仍需占用的全部文件。省略时沿用原清单。续领复用原编号和起始时间，截止时间只会向后延。
- 租约到期后不能续期或完成。确认任务仍需继续，再去掉旧的 `--lease` 重新认领，并保存新标识。确认原执行者已停止且确需交接时，才可使用 `claim --force`。接管会换发标识，仍要检查其他任务的文件占用。
- 引入 `lease_id` 之前的旧锁没有租约标识。确认是这类旧锁后，原执行者可以沿用旧命令续期、完成或释放，也可用原客户端标签续领一次来获取新标识。v3.0.0 已支持租约，带标识的任务始终需要 `--lease`。
- `expires_at_ts` 为 Unix 时间戳，单位是秒。`expires_at` 按读取方的本地时区显示。v3.0.0 续期时会把剩余时间截到整分钟，旧文本可能提前近一分钟。新版查看看板、身份或冲突时会按有效时间戳换算，不会为校正显示改写原锁。时间戳缺失或损坏时先核对任务归属，不能据此认定租约已过期。
- 升级前先暂停旧脚本的写入，再用新版 `board` 核查项目。旧版可能在加锁前初始化登记表，也无法识别新版的中断恢复记录。多个客户端完成升级后再恢复写入，并确保各机器系统时钟一致。
- `check-file` 只反映检查时刻的文件状态，实际排他占用由 `claim` 决定。没有声明 `--files` 时，只能保证相同任务编号互斥。

## 命令速查

| 子命令 | 主要参数 | 结果 |
|---|---|---|
| `claim` | `--task`、`--task-id`、`--client`、`--files`、`--ttl`、`--json` | 成功后保存租约。续领时加 `--lease` |
| `renew` | `--task-id`、`--lease`、`--extend` | 延长当前有效期 |
| `done` | `--task-id`、`--lease`、`--changes`、`--api`、`--files`、`--skills`、`--mcps`、`--tools` | 更新登记和工作日志，解除占用 |
| `release` | `--task-id`、`--lease`、`--reason` | 放弃或交接。已无锁时重复释放也会成功 |
| `check-file` | `--files` | 检查指定文件是否已被占用 |
| `board` | 可选 `--refresh` | 查看实时任务及无法确认的锁。加参数将看板写回已有工作区 |
| `whoami` | 可选 `--root` | 查看当前项目、台账路径、有效任务和占用状态 |
| `log` | `--limit` | 查看近期登记，默认 15 行，行数必须是正整数 |
| `gc` | 可选 `--root` | 清理过期锁。缺少时间戳和租约标识的旧锁按文件年龄和默认租期处理，不清除期限损坏的新锁 |

退出码 0 表示命令成功，1 表示操作被拒或检测到确定的冲突，2 表示参数解析失败，4 表示项目目录不可用、锁状态无法确认或等待超时。只有 `check-file` 返回 0 才能判定本次检查没有冲突。

## 查询和刷新

`board`、`whoami`、`log` 和 `check-file` 可直接在已有项目根目录运行。项目还没有台账时，查询不会创建 `agent_word/`。误拼项目路径或无法读取锁目录时，`check-file` 返回 4，先核对 `--root` 和目录权限。

`board` 根据当前任务锁实时渲染，不依赖磁盘看板。需要更新已有工作区的 `任务认领表.md` 时，运行 `python scripts/nm_register.py board --refresh --root "../my-project"`。内容相同就保留原文件。遇到上次进程中断遗留的事务时，查询会先按下文的流程恢复。

## 台账和客户端

`agent_word/任务认领表.md` 从 `.locks/` 中的任务锁生成。`工作登记表.md` 记录每轮的任务编号、持有者和状态。`工作日志.md` 保存完成说明，`技能建议.md` 保存用过的技能和工具。每个客户端标签独立递增编号，例如 `NM-CODE-001` 和 `NM-CUR-001`。常用标签有 `CODE`、`CUR`、`CLAUDE`、`DS`、`WB`、`DB`。

独立副本尚未确认本机配置，或共享快照的来源异常时，协同命令仍可处理项目台账，但会跳过数据库、统计、项目登记和自动同步。按[独立副本配置说明](../../references/upgrade-guide.md#独立副本和本机配置)确认本机存储后，副本可在本地登记，仍不会调度自动同步。

将 `agent_word/` 加到项目的 `.gitignore`。共享同一工作目录的执行者才能看到同一批本地锁。不要手工删除正在使用的锁。看板刷新失败时可重新运行 `board --refresh`。登记或工作日志被其他程序独占时，先解除文件占用，再用原租约重试。

## 中断恢复

手工编辑台账前先暂停协同写入。更新会沿用已有文件的 UTF-8 BOM 和换行格式。若提示台账已被其他程序改动，说明本次提交前发现了新内容，当前任务锁已保留。先停止其他写入，核对文件和 `board`，再用仍有效的原租约重试。首次认领失败则重新认领。`任务认领表.md` 是自动生成的看板，请将手工备注另存。

`agent_word/.locks/task_coordination.lock` 用于短时间保护台账写入。遇到超时，先到持有端按进程号核对。其他主机、不同系统或权限不足时，不能凭本机查不到进程就认定它已退出。确认所有持有者均已退出后，再备份并移出提示中的排他锁，保留任务租约和恢复记录。

多文件更新时，先保存本机台账的恢复材料，最后发布或删除任务锁。进程意外退出后，下一次认领或查询会先核对状态。未提交的变更会回滚，已提交的结果保留。

如果中断后有人手工修改了台账，自动恢复会停止，保留现有文件和 `agent_word/.locks/.nm-pending.json`。确认没有活跃写入后，先备份工作目录，比对登记表、日志和任务锁。需要保留手工修改时，先将改动另存，恢复到中断时的内容，运行 `board` 让恢复流程完成，再逐项合并手工变更。不要直接删除恢复材料。
