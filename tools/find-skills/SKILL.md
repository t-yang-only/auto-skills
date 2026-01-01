---
name: find-skills
description: Helps users discover and install agent skills when they ask questions like "how do I do X", "find a skill for X", "is there a skill that can...", or express interest in extending capabilities. This skill should be used when the user is looking for functionality that might exist as an installable skill.
---

# Find Skills

This skill helps you discover and install skills from the open agent skills ecosystem.

## When to Use This Skill

Use this skill when the user:

- Asks "how do I do X" where X might be a common task with an existing skill
- Says "find a skill for X" or "is there a skill for X"
- Asks "can you do X" where X is a specialized capability
- Expresses interest in extending agent capabilities
- Wants to search for tools, templates, or workflows
- Mentions they wish they had help with a specific domain (design, testing, deployment, etc.)

## What is the Skills CLI?

The Skills CLI (`npx skills`) is the package manager for the open agent skills ecosystem. Skills are modular packages that extend agent capabilities with specialized knowledge, workflows, and tools.

**Key commands:**

- `npx --yes skills find [query] [--owner <owner>]` - Search for skills interactively or by keyword, optionally scoped to a GitHub owner
- `npx --yes skills add <package>` - Install a skill from GitHub or other sources
- `npx --yes skills update` - Update all installed skills

**Browse skills at:** https://skills.sh/

## How to Help Users Find Skills

### Step 1: Understand What They Need

When a user asks for help with something, identify:

1. The domain (e.g., React, testing, design, deployment)
2. The specific task (e.g., writing tests, creating animations, reviewing PRs)
3. Whether this is a common enough task that a skill likely exists

### Step 2: Check the Leaderboard First

Before running a CLI search, check the [skills.sh leaderboard](https://skills.sh/) to see if a well-known skill already exists for the domain. The leaderboard ranks skills by total installs, surfacing the most popular and battle-tested options.

For example, top skills for web development include:
- `vercel-labs/agent-skills` — React, Next.js, web design (100K+ installs each)
- `anthropics/skills` — Frontend design, document processing (100K+ installs)

### Step 3: Search for Skills

If the leaderboard doesn't cover the user's need, run the find command:

```bash
npx --yes skills find [query] [--owner <owner>]
```

> **首次运行会慢，别当成工具坏了**：`npx skills` 首跑要在本机下载 skills CLI，下载期间**没有任何输出**
> （单次观察：首跑 180s 超时无输出；装完后再跑同一条命令 10s 内返回 7 条带 installs 的结果）。
> 所以**先预热再查**：`npx --yes skills --version` 只装包不搜索、也不上报遥测（单次 5.6s；
> 它会做一次本地环境探测，但不发搜索请求），拿到版本号说明 **CLI 能启动**。
> 预热只解决「包有没有下好」，不解决「首跑慢」——真下载的是同一个包。
> **一律带 `--yes`**：TTY 下遇到需要安装或上游发新版时，不带它会卡在 `Ok to proceed?`。
> 但「能启动」不等于「搜得到」——`find` 还要请求远程服务，两者要分开判断。
>
> > **`find` 的请求失败会被静默吞成「0 结果」**：上游 `searchSkillsAPI` 的实现是
> > `fetchSearchMatches(...).catch(() => [])` —— 网络不通、非 2xx（429/5xx 会抛
> > `SKILLS_SEARCH_FAILED`）与 JSON 解析错误统统变成空数组，命令行**不报错、退出码 0**，
> > 只打印 `No skills found for "<query>"`（带 `--owner` 时附 `from owner "<owner>"`）。
> > 所以 **0 条 ≠ 社区没有**：先换个已知能搜到的词（如 `code review`）验证网络，再下结论。
> > 注意两词查询在精确命中不足 10 条时会额外并发请求子词（最多 3 次），限流场景会放大请求。
>
> 预热也失败、或 npx 不可用时，若缓存里已有 skills 包可直接跑缓存入口（`_npx` 下目录名是随机 hash，**先定位再用**）：
>
> ```powershell
> # 先确认缓存根（自定义过 cache 的机器不是默认路径）
> npm config get cache
> # 再按该根定位入口；可能有多份副本，用 --version 核对后再用能对上的一份
> Get-ChildItem "$(npm config get cache)\_npx\*\node_modules\skills\bin\cli.mjs" |
>   ForEach-Object { $p = $_.FullName; "$p  ->  " + (& node $p --version) }
> # 再：node <核对过版本的那条路径> find <query>   （单次观察 3.7s）
> ```

For example:

- User asks "how do I make my React app faster?" → `npx --yes skills find react performance`
- User asks "can you help me with PR reviews?" → `npx --yes skills find pr review`
- User asks "I need to create a changelog" → `npx --yes skills find changelog`

### Step 4: Verify Quality Before Recommending

**Do not recommend a skill based solely on search results.** Always verify:

1. **Install count** — Prefer skills with 1K+ installs. Be cautious with anything under 100.
2. **Source reputation** — Official sources (`vercel-labs`, `anthropics`, `microsoft`) are more trustworthy than unknown authors.
3. **GitHub stars** — Check the source repository. A skill from a repo with <100 stars should be treated with skepticism.

### Step 5: Present Options to the User

When you find relevant skills, present them to the user with:

1. The skill name and what it does
2. The install count and source
3. The install command they can run
4. A link to learn more at skills.sh

Example response:

```
I found a skill that might help! The "react-best-practices" skill provides
React and Next.js performance optimization guidelines from Vercel Engineering.
(185K installs)

To install it:
npx --yes skills add vercel-labs/agent-skills@react-best-practices

Learn more: https://skills.sh/vercel-labs/agent-skills/react-best-practices
```

### Step 6: Offer to Install

If the user wants to proceed, you can install the skill for them:

```bash
npx --yes skills add <owner/repo@skill> -g -y
```

The `-g` flag installs globally (user-level) and `-y` skips confirmation prompts.

### Step 7: Register It in This Repo (Required)

`npx --yes skills add` only drops the skill into the global directory — it does **not**
enter this repo's ledger, so `auto_router` will never route to it. After installing, run
(the same rule as `tools/skill-discovery/SKILL.md` and `tools/skillnet/SKILL.md`):

```bash
python scripts/auto_router.py install-skill <技能目录>
```

> A skill that is installed but not registered is invisible to routing — the user will
> keep being told "no skill for that" even though one is on disk.

## Common Skill Categories

When searching, consider these common categories:

| Category        | Example Queries                          |
| --------------- | ---------------------------------------- |
| Web Development | react, nextjs, typescript, css, tailwind |
| Testing         | testing, jest, playwright, e2e           |
| DevOps          | deploy, docker, kubernetes, ci-cd        |
| Documentation   | docs, readme, changelog, api-docs        |
| Code Quality    | review, lint, refactor, best-practices   |
| Design          | ui, ux, design-system, accessibility     |
| Productivity    | workflow, automation, git                |

## Tips for Effective Searches

1. **Use specific keywords**: "react testing" is better than just "testing"
2. **Try alternative terms**: If "deploy" doesn't work, try "deployment" or "ci-cd"
3. **Check popular sources**: Many skills come from `vercel-labs/agent-skills` or `ComposioHQ/awesome-claude-skills`

## When No Skills Are Found

If no relevant skills exist:

1. Acknowledge that no existing skill was found
2. Offer to help with the task directly using your general capabilities
3. Suggest the user could create their own skill with `npx --yes skills init`

Example:

```
I searched for skills related to "xyz" but didn't find any matches.
I can still help you with this task directly! Would you like me to proceed?

If this is something you do often, you could create your own skill:
npx --yes skills init my-xyz-skill
```
