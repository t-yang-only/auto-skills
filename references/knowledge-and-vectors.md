# 私有知识的准入、撤回与向量接口

有两种入口。想在已有 Markdown 笔记里找资料，用 `kb search`。想让多个客户端复用一条核对过的结论，先将其作为候选知识提交。注册 Markdown 文件夹不会把整个文件夹送去审核、上传或生成向量。

## 选择适合保存的内容

| 内容 | 建议存放位置 | 复核重点 |
| --- | --- | --- |
| 有出处的项目决定或验证过的操作步骤 | 项目知识条目 | 适用范围、依据与结论是否完整 |
| 当前任务进度和文件所有权 | `agent_word/` | 占用范围、截止时间与交接状态 |
| 用户明确要求长期保留的偏好 | 个人记忆或项目记忆 | 用户意愿与作用域 |
| 临时猜测、原始对话、密钥、调试转储 | 保持在业务允许的原位置 | 先提炼、核验、去除敏感信息 |

一条候选只描述一个可复用的结论。例如“导出任务在最后一条记录写入后再关闭输出流。回归用例覆盖单行文件和空文件。”比“刚才的问题修好了”更适合再次检索。`source` 填能让审阅者找到依据的相对路径或标签。自动检查只能筛出一部分风险，审阅者仍需核实内容。正文可以引用公开 API 的普通路径或文档链接。检查项包括本机目录、凭据、带查询参数的临时链接、邮箱以及聊天导出中的角色和原文。用相对文档路径或项目短名代替本机地址。

| 待处理的内容 | 建议 |
| --- | --- |
| 整段聊天、`prompt` 原文、`speaker/text` 或 `from/value` 对话记录 | 提取经过验证的结论，再标明出处 |
| 用户主目录下的工作副本或个人邮箱 | 改为仓库相对路径和团队职责 |
| 仅提到 `prompt-lab` 工具名或 `<user>` 占位符的技术说明 | 可以作为普通结论预演，仍需核对其余内容 |

项目短名与原文分开检查。`prompt` 可以作为项目标识或普通检索词。带有单独标题行的原文，例如 `## Prompt`、`### User Prompt` 或“用户输入原文”后跟聊天内容，会在候选阶段被拒绝。相同查询只在本机检索。若原来已保存的记录遇到更严格的检查，用 `kb audit` 核对 `unverified`。先保留原件和备份，复核内容与来源后重新提炼，不要直接修改校验值。

## 提交与复核

以下命令在 auto-skills 根目录运行。`--project` 使用稳定的项目短名，同一短名共享队列和索引范围。内容从 UTF-8 标准输入读取。请避免在命令行、标题、来源字段或终端历史中写入私密值。

### 先预演

```sh
printf '%s\n' '导出任务应在最后一条记录写入后再关闭输出流。' | python scripts/knowledge_base.py propose --project demo --kind decision --title "导出顺序" --source docs/export.md --dry-run --json
```

若 `action` 为 `would_stage`，确认内容后去掉 `--dry-run` 即可提交。PowerShell 7 可以从一份已核对的 UTF-8 文件读取内容。

```powershell
Get-Content -LiteralPath ./note.md -Encoding utf8 -Raw | python scripts/knowledge_base.py propose --project demo --kind decision --title '导出顺序' --source docs/export.md --json
```

支持 `fact`、`decision`、`procedure`、`lesson`、`preference` 五类。项目短名最长 64 个字符，标题最长 160 个字符，正文最长 8000 个字符，整条规范化 JSON 上限 32 KiB，预演会预留审核时间和状态所需的字节。以 UTF-8 和单个 LF 换行计算，Git 检出时改为 CRLF 仍可读取。相同项目和归一化正文得到同一个条目标识，改标题或来源不会覆盖旧记录。重复提交时，`different_fields` 列出差异字段名，空列表表示内容和属性相同。预演不回显新旧字段的值。

### 按标识审核

把命令里的 `ENTRY_ID` 换成返回的 32 位小写十六进制标识。列表只显示元数据，指定完整标识才显示正文。审阅者应核对正文、来源和目标项目。

```sh
python scripts/knowledge_base.py review --project demo --json
python scripts/knowledge_base.py review --project demo --id ENTRY_ID --json
python scripts/knowledge_base.py approve ENTRY_ID --project demo --expected-digest REVIEWED_DIGEST
python scripts/auto_router.py kb review --project demo --state approved --query "导出"
python scripts/auto_router.py kb vector-status --project demo --json
```

列表按条目标识升序排列，每次显示 20 条。可用 `--limit` 调整为 1 至 100 条。`count` 表示本次符合筛选条件的总数。`next_after` 为空时已经到末页，否则保持项目、状态和查询条件不变，将返回的标识传给 `--after` 继续查看。上一页的末条记录已处理也能继续。翻页期间若有新增条目，最后从第一页再核对一次。`--id` 查看单条记录时不能使用 `--after`。

`REVIEWED_DIGEST` 对应本次 `review --id ENTRY_ID --json` 的 `entries[0].digest`，是 64 位小写十六进制摘要。核对完整正文后再传入。`approve`、`reject`、`revoke` 都支持 `--expected-digest`，多人协作时建议使用。撤回前先加 `--state approved` 获取已批准版本的摘要。后续发生变更时，旧摘要不能批准新内容。

| 操作 | 结果 | 再次提交相同内容 |
| --- | --- | --- |
| `propose` | 新条目仅进入待审目录 | 返回 `duplicate`，保留原条目 |
| `approve` | 进入本项目的已批准清单 | 仍按相同条目处理 |
| `reject` | 移除候选正文，保留本地拒绝标记 | 需 `--reopen` 回到待审 |
| `revoke` | 退出已批准清单，保留本地撤回标记 | 需 `--reopen` 和重新审核 |

```sh
python scripts/knowledge_base.py reject ENTRY_ID --project demo
python scripts/knowledge_base.py revoke ENTRY_ID --project demo
```

以上两个操作分别用于待审和已批准条目，按状态选一个。`auto_router.py kb` 只开放查询。需要改变状态时使用 `knowledge_base.py`。未获授权的客户端不应自动批准条目。

新建条目使用第 2 版格式，`submission_id` 标记每次提交，条目标识仍按项目和归一化正文生成。已存在的第 1 版记录可以继续读取和审核，无需批量转换。即便同一秒内用相同内容重新提交，上一轮审核的摘要也不能用于批准这一轮。审核中途若另一客户端写入同一标识的记录，会保留已经存在的版本和本机草稿。先检查 `revision_conflict` 再处理。

### 如何处理拒绝或冲突

使用 `--json` 时，内容或状态检查失败会把原因写入标准错误中的 `code` 字段。请完整拼写 `--reopen`、`--apply` 等选项，命令行参数错误显示用法并返回 2。不要将整个拒绝样本贴入操作日志。

| 结果或错误码 | 处理办法 |
| --- | --- |
| `insufficient_content` | 补充可复用的结论、依据或适用范围 |
| `entry_too_large` | 缩短标题、正文或来源。多条结论分开提交，分别核对出处 |
| `raw_transcript`、`untrusted_instruction` | 去掉原始会话和控制指令，仅保留可核验的事实 |
| `private_context`、`sensitive` | 移除本机定位信息、个人标识和敏感值，再重新预演 |
| `stale_review` | 审批版本已变化。重新读完整条目并核对摘要 |
| `revision_conflict` | 比较本机草稿和另一设备批准的来源。两份记录保留，避免直接覆盖 |
| `discarded_pending` | 审阅者明确拒绝了不同版本的本机草稿，已批准版本仍然有效 |
| `preserved_pending: true` | 撤回时发现另一份草稿，原文仍在本机待审目录中。核对后用原草稿和 `--reopen` 恢复待审 |

普通重复提交不会改动已批准的版本。若同一结论需要更换标题或来源，先核对现有版本，再明确撤回并带 `--reopen` 提交。拒绝和撤回的本地标记只保留项目、标识、时间、状态和被审版本的摘要。它们不会保存正文。

### 排查已有条目

先看本机准入检查。第一条命令汇总所选项目，第二条只查一个完整的条目标识。两条都不改文件、不输出标题、来源、正文或文件名，也不连接模型。

```sh
python -B scripts/auto_router.py kb audit --project demo --json
python -B scripts/knowledge_base.py audit --project demo --id ENTRY_ID --json
```

若发现问题但不清楚是哪一条，可在获准查看该项目的终端使用以下命令。问题列表只返回已核实属于本项目的标识和问题类别，不显示标题、正文、来源或其他项目的标识。

```sh
python -B scripts/auto_router.py kb audit --project demo --show-ids --limit 20 --json
```

`affected_count` 为有问题的条目总数。同一条目的多个问题合并在一行。`entries` 给出本页标识和各自的 `issues`。若 `next_after` 有值，保留 `--show-ids` 并传入 `--after 上页末条标识`。每页默认 20 条，最多 100 条。不要与 `--id` 同用。标识也应在项目授权范围内传递。

- `counts` 只统计能核实属于本项目的待审、批准、拒绝和撤回记录。
- `issues` 反映同一条目并存的版本。遇到 `finish_approval`、`finish_rejection`、`finish_withdrawal`，先保留原件并核对上一次审批操作，再用原标识和已审阅的版本摘要重试。出现 `revision_conflict` 或 `preserved_pending` 时，先比较两份来源，避免覆盖不同版本。拒绝标记已写入但原草稿尚未移除时，带 `--reopen` 重新提交相同内容会启动新一轮审批。
- `unverified` 单独统计无法可靠确认归属的文件。全量检查会经过同一知识目录中的所有项目，此项可能来自其他项目。用已知的 `--id` 缩小核查范围。修复前先保留原件，避免直接修改状态或摘要。
- 退出码 0 表示未发现异常，1 表示有待核查的记录，2 表示参数或存储访问出错。检查过程中若有人正在写入，等写入结束后再核对一次。是否会提交到私有库还需查看 `sync_evolution.py --plan --json`。

## 存储与同步边界

默认位置是 `.evolution/knowledge/`。独立测试可将 `AUTO_SKILLS_KNOWLEDGE_DIR` 指向新的绝对路径。此变量只改变知识目录，不会把外部目录加入 Git 同步范围。

| 子目录 | 保存的数据 | 自动提交到私有库 |
| --- | --- | --- |
| `pending/` | 待审条目 | 排除 |
| `approved/` | 已批准的规范化记录 | 默认排除，显式允许后仍需通过内容和状态校验 |
| `decisions/` | 拒绝与撤回标记 | 排除 |
| `index/` | 本地向量索引 | 排除 |

若确实要跨机器同步已批准的知识，在本机 `.evolution/config.yaml` 合并以下选项。先查看 [升级指南](upgrade-guide.md)，再用 `python scripts/sync_evolution.py --plan --json` 预览。知识管理命令本身不推送到远端。

```yaml
knowledge:
  sync_approved: true
```

仅检查 `knowledge/approved/<id>.json`。文件名、字段、状态、版本摘要、来源、文本内容和撤回标记均参与判断。校验值用于识别变更。文件系统访问权限和审核人的实际授权仍由使用方管理，跨机器协作时应只信任已核实的来源。

撤回后当前项目不会再从检索接口返回该记录。同步开启时，已跟踪条目的删除可在下一次合规同步中传播。Git 历史、备份、其他设备的旧副本和外部服务留存仍需分别处理。关闭同步后本机变动不会替远端清理历史。

如果另一台机器重新批准了你已在本机撤回的记录，`--pull` 可能提示 `incoming-history-blocked`，原因包含 `withdrawn`。先核对来源和重新批准的依据。若决定重新接纳，用同一项目和原内容带 `--reopen` 提交，使记录回到待审状态，再拉取并运行 `kb audit`。若出现 `revision_conflict`，先分别查看待审和已批准版本。确认放弃本机草稿时才可运行 `reject`，返回 `discarded_pending` 表示已批准的版本仍保留。要维持原撤回决定时，请保留标记，先与其他维护者核对。

## 向量库接入

默认没有启用向量服务，也不会下载模型。`vector_store.py` 提供版本化的 Python 接口和一个本地 SQLite 参考实现。索引只保存分区信息、条目标识、版本摘要与数值向量。向量也可能携带敏感信息，应与原始知识按同样的权限保护。

| 接口 | 调用约定 |
| --- | --- |
| `Embedder.model_id` 和 `dimension` | 使用稳定、含版本的模型名以及固定维数。换模型应换名 |
| `Embedder.embed(texts)` | 按输入顺序返回等量有限、非零、等维向量。向量和批次都要有确定顺序。建索引时输入标题和正文，查询时输入查询词 |
| `VectorStore.manifest(scope)` | 返回本分区的条目标识到已批准版本摘要的映射 |
| `VectorStore.apply(scope, upserts, removed, expected=...)` | 原子应用增删，清单有变时拒绝。返回成功前须让 `manifest` 能读到已提交的全部版本 |
| `VectorStore.query(scope, vector, limit)` | 按余弦相似度返回 `Match(id, digest, score)`，限定项目、模型和维数 |

### 无网络的最小示例

以下代码可在项目根目录直接运行。示例只用词频把接口串起来，适合验证输入输出。正式检索应注入经过评估的模型。`TemporaryDirectory` 会在退出时清理示例文件。

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from scripts.knowledge_entries import KnowledgeStore
from scripts.vector_store import SQLiteVectorStore, retrieve, sync_index


class DemoEmbedder:
    model_id = "word-count-demo-v1"
    dimension = 3

    def embed(self, texts):
        return [[1.0, t.count("导出"), t.count("校验")] for t in texts]


with TemporaryDirectory() as tmp:
    kb = KnowledgeStore(Path(tmp).resolve() / "notes")
    item = kb.propose(project="demo", title="导出顺序",
                      text="导出任务在最后一条记录写完后关闭输出流。",
                      kind="decision", source="docs/export.md")
    draft = kb.list("demo", ident=item["id"])[0]
    assert draft["source"] == "docs/export.md"
    kb.transition("demo", item["id"], "approve", expected_digest=draft["digest"])
    settings = dict(store=SQLiteVectorStore(kb), embedder=DemoEmbedder(), enabled=True)
    print(sync_index(kb, "demo", dry_run=True, **settings))
    print(sync_index(kb, "demo", **settings))
    answer = retrieve(kb, "demo", "导出", **settings)
    assert answer["mode"] == "vector" and answer["hits"][0]["id"] == item["id"]
    kb.transition("demo", item["id"], "revoke")
    assert not retrieve(kb, "demo", "导出", **settings)["hits"]
    assert sync_index(kb, "demo", **settings)["removed"] == 1
```

`enabled=True` 才会调用适配器。索引与项目、模型版本和维数绑定。相同内容再次同步时不重复生成向量。本地 SQLite 实现会在每批生成后将向量编码为最终的单精度数值，所有批次通过检查后才统一提交。`batch_size` 控制每次发送给模型的条数，范围为 1 到 256，默认 32。待提交的向量仍会占用与本次增量总量成比例的内存。审核状态或清单发生变化时，应在最新状态上重试。已撤回条目的向量在相应分区再次同步后移除。换模型后仍应单独管理旧分区的留存。

维数限 1 到 8192，允许整数标量。向量坐标和相似度应为有限实数，布尔值和数字字符串无效。可直接返回按行排列的 NumPy 浮点数组和 `float32` 相似度，核心代码无须安装 NumPy。维数在写入 SQLite 前转换为 Python 整数，返回分数为 Python 浮点数。每次查询最多返回 `limit` 行。客户端先核对标识、版本和分数，再按分数降序排列，相同条目只保留最高分，平分按标识升序。

`retrieve` 默认做字面检索。索引缺失、过期、不可用、返回过多或没有有效命中时会回退，并在 `reason` 中说明原因。命中结果需对照本地现有的已批准条目复核。SQLite 参考实现执行精确余弦扫描，适合小规模本地索引。替换为向量数据库时保持这套分区、版本检查和撤回语义。

### 多台机器共用一个向量库

把 `store` 换成自定义适配器之前，先用空的测试分区核对新增、重复写入、并发冲突、撤回和失败后重试。可参考 [双客户端离线测试](../scripts/_test_vector_store.py) 中的 `SharedIndex`。调用方负责选择服务地址、认证方式和留存策略。服务侧应按项目、模型版本和维数隔离记录。嵌入服务会接收获批条目的标题和正文，查询时也可能收到查询词。仅向已获准使用的服务提供数据。

新机器可能只有一部分知识。`sync_index(..., enabled=True, dry_run=True)` 会读取所选适配器的清单，统计差异，不会调用嵌入模型或提交更新。若适配器连接远端，读取清单可能需要联网。

| 预演字段 | 如何处理 |
| --- | --- |
| `unverified_removals` | 本机没有与远端版本匹配的撤回记录。先检查是否遗漏了拉取或选错了项目 |
| `replacements` | 同一条目在两端的审核版本不同。先核对来源、项目和两端批准状态 |
| `review_digest` | 绑定这次预演的分区、现有索引和本机已批准版本。任一侧发生变化后应重新预演 |

只有两端版本精确匹配的本机撤回记录才可直接触发共享删除。其他删除或覆盖默认停止。核对结果确实需要应用后，才在正式调用中传入 `reviewed_digest=本次确认的摘要`。请勿在脚本中自动转填。摘要用于检测变化，服务本身仍需校验写入权限。提交返回后会回读清单，无法确认时应先核对实际结果，再按最新清单重试。

### 复核并清理本地索引

```sh
python scripts/knowledge_base.py vector-status --project demo --json
python scripts/knowledge_base.py vector-prune --project demo --json
python scripts/knowledge_base.py vector-prune --project demo --apply --json
```

`approved_count` 统计当前有效条目。`indexed_count` 为该项目所有模型的索引行数，同一条目被两个版本编码会占两行。`partitions` 按模型和维数分别列出最新、失效、缺失和损坏的数量。`stale_count` 包括已撤回或版本摘要已变的索引行。`invalid_count` 表示仍引用当前版本，但长度、数据类型、数值或单位长度校验失败的向量。这类分区的 `ready` 为 `false`。用同一模型和维数预演 `sync_index`，`repairs` 显示需重建的条数，包含在 `upserts` 中。正式同步仅重新生成新增、变化或损坏的向量。

`vector-prune` 默认预览。`--apply` 会重新核对当前批准状态，仅删除所选项目在本地 SQLite 索引中的失效行，跨所有模型版本生效。不会删除知识、调用模型或联系外部向量库，也不会清空仍引用有效版本的旧模型分区。若使用其他适配器，请在各分区运行 `sync_index` 并根据服务方的保留策略另行处理备份。

预览只读取稳定的单文件快照。存在配套守卫时会先等待写入结束。已有本地索引被其他程序切换为 WAL 模式时，确认所有写入已结束且没有附属日志后可以预览。参考实现的更新操作使用回滚日志模式。请保留备份，避免在原索引上混用两种模式。索引主文件缺失但仍有日志、表结构与版本不符，或读取时发生变动时，先核对本机文件，再决定是否从已批准条目重建。关于只读打开 WAL 时辅助文件的行为，可参阅 [SQLite 的说明](https://www.sqlite.org/wal.html#read_only_databases)。

索引更新中断时，请保留 SQLite 数据库和旁边的日志文件。`vector-status` 和 `sync_index(..., dry_run=True)` 都只读。如果 SQLite 需要写入才能恢复，它们可能暂时报错。确认本地索引及调用参数后，可用原来的 `sync_index(..., enabled=True)` 重新执行正式更新。参考适配器会先核对格式，交由 SQLite 恢复未完成的事务，再重新计算增量。出现其他格式或无关数据库时，请保留原件并核查路径。有关回滚日志的原理见 [SQLite 文件锁与事务恢复](https://www.sqlite.org/lockingv3.html#dealing_with_hot_journals)。

各批次开始前会重新核对模型版本和向量维数。含本地地址、原始对话或受限内容的查询只做本机字面检索。适配器返回的匹配条数不得超过请求的 `limit`。检索时会重新核对项目和审核状态，适配器异常时会回退到本地检索。

外部嵌入服务会接收到待编码的标题、正文或查询。启用前应核对使用权限、网络边界、保存期限和删除能力。默认安装不包含任何云端服务配置或凭据。
