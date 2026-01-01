---
name: skill-discovery
description: "搜索并评估社区 Agent Skill。当用户要 find/install skill、问「有没有 skill 能做 X」、或需从 skills.sh / SkillNet 发现能力时使用。"
---

# Skill Discovery

## 搜索流程

### 1. 明确需求

- 领域（React、测试、部署…）
- 具体任务（写测试、PR review…）
- 目标 agent（默认 Cursor）

### 2. 搜索（按优先级）

```bash
# skills.sh CLI 首跑要下载 CLI、期间无输出。单次观察：首跑 >180s 无输出；预热后 find 约 10s。
# 两个数字都是**单次观察**，随网络与查询词波动，不要当预期值。
# 注意：find 的网络失败被上游 .catch(() => []) 静默吞成「0 结果」——0 条时先排除网络，再说不存在
npx --yes skills find <关键词>

# 可选：SkillNet MCP（若已配置）
# skillnet search "<keyword>" --limit 5
```

也可浏览 [skills.sh](https://skills.sh/) 排行榜。

### 3. 安装前校验

| 检查项 | 标准 |
|--------|------|
| 安装量 | 优先 1K+；<100 需谨慎 |
| 来源 | 优先 vercel-labs、anthropics、microsoft 等 |
| 审计 | `skillshare audit <path-or-url>`（若已安装） |
| 脚本 | **禁止**自动执行 skill 内脚本，须人工审阅 |

### 4. 安装

```bash
npx --yes skills add <owner/repo@skill-name> -g -y
# 不带 `-a`：让 skills 自己探测当前宿主（写死 `-a cursor` 只在 Cursor 里对）
```

可选收编到 hub：

```bash
skm adopt --dry-run
skm adopt --yes
skm enable <skill-name> --for cursor
```

### 5. 装完要纳管（否则装了也用不上）

`npx skills add` 只把技能放进宿主的 skills 目录，本仓的路由器还看不到它。
要让它能被自然语言命中，纳管进本仓：

```bash
# 收进私有进化区（.evolution/custom_skills/），并登记到 registry.json
python scripts/auto_router.py install-skill <装好的技能目录>
# 等价入口（可指定类别/目标区）：
python scripts/tool_onboarder.py --add <目录> --category acquire --target custom
```

纳管后**触发词来自三处**：技能目录名、registry.json 的 `keywords` 字段、
SKILL.md 的 description 里抽出的英文技术词。中文触发词不会被自动抽取
（「审查」「测试」这类词几乎都能命中内置成员，乱派生会把私有技能变成到处
抢活的路由噪声），需要中文命中就手填 `keywords`，例如：

```json
{"tools": {"my-skill": {"category": "acquire", "keywords": ["数据看板", "指标口径"]}}}
```

`--category acquire` 会被写进 SKILL.md 的 `x-category`（持久）。只手改 registry.json
的 `category` 是无效的：下一次 `--scan` 会按 `infer_category` 重建台账，把值覆盖回去。

### 6. 纳管门禁会拦什么（别等它红了才回头改）

`--add` 在**写盘之前**跑一道门禁，阻断项直接拒绝，磁盘不留任何痕迹：

| 阻断项 | 触发条件 | 怎么改 |
|---|---|---|
| `no-skill-md` | 目录里没有 SKILL.md | 补 frontmatter（单行 `name` + `description`），写明「什么时候用」 |
| `bom` | SKILL.md 带 UTF-8 BOM | 用无 BOM 的 UTF-8 重写（BOM 会让 frontmatter 解析失败，台账退化成「无描述」） |
| `no-description` / `placeholder-description` | description 缺失，或还是 TODO/占位 | 写成「做什么 + 何时用」；占位描述等于技能不可被发现 |
| `untrusted-text` | 正文含零宽/控制字符，或长 base64/hex | 「藏东西」的信号，清掉再纳管 |

只提示不阻断：`short-description`（不足 60 字符）、`no-trigger`（没有 `Use when`/`当…时`）、
`instruction-shape`（正文里出现 `system:`、`curl -x` 这类指令形状——技能文档本来就是写给
agent 的指令，通常正常，但来源不可信时要人工看一眼）。

### 7. 装完要验，不对要能退

验三件事，缺一件就会出现「装了但永远不会被用上」：

```bash
# ① 路由能不能命中：用一句自然说法（别用技能名），看 pipeline 里有没有它
python scripts/auto_router.py route "帮我做一次数据看板"
# ② 成员路径可解析：route 输出里 pipeline[].path 必须真实存在
# ③ description 是单行、非「无描述」、非占位
python scripts/tool_onboarder.py --list
```

`route` 的判据：`pipeline` 里出现目标成员，且 `primary_focus` 不是 `direct_reply`
（是 `direct_reply` + `pipeline_empty_reason=no_member_matched` 就说明一句都没命中）。
只想验证、不想记路由账本时，把 `AUTO_SKILLS_STATS_DIR` 指到临时目录再跑。

不对就退，先看计划再真删：

```bash
python scripts/tool_onboarder.py --remove my-skill --dry-run
python scripts/tool_onboarder.py --remove my-skill
```

`--remove` 会删目录、重扫台账（registry 条目同步消失）、记一条 `skill.remove` 操作日志。
若技能当初是宿主侧用 `npx --yes skills add` 装的，还要在宿主里
`npx --yes skills remove <技能名>` 才算清干净——两条路径各自留东西，只做一边会留下孤儿。
（`--yes` 不能省：缺了它会在 TTY 下卡在 `Ok to proceed?`。）

## 未找到时

1. 说明无匹配 skill
2. 用通用能力直接帮助用户
3. 建议 `npx --yes skills init my-skill` 自建，或把外部技能纳管进 `.evolution/custom_skills/`
   （`--yes` 不能省：缺了它会在 TTY 下卡在 `Ok to proceed?`）

## 禁止

- 仅凭搜索结果推荐，不校验来源与安装量
- 未经用户确认批量安装
- 将 token 写入 skill 或安装命令
