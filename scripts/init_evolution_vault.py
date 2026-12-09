#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
init_evolution_vault.py — 个人私有进化仓库初始化与双轨隔离向导 (Dual-Track Evolution Vault)
========================================================================================
核心架构与设计思想：
1. 【双轨架构隔离 (Dual-Track Isolation)】：
   - 轨道 A (公共上游核心)：auto-skills 公开 Git 仓库（上游公开仓库），保持通用开源工程基座。
     用户随时可通过 `git pull origin main` 无缝拉取上游核心代码与新工具更新。
   - 轨道 B (用户私有进化)：`.evolution/` 目录已被 `.gitignore` 严格忽略，独立成为用户私有的 Git 仓库。
     用户的个人使用习惯、隐私凭据、自定义孵化技能、项目经验与 Obsidian 知识沉淀全部落盘在此。
     上游公共仓库更新时，绝对不覆盖、不冲突、不泄露用户的私有进化内容！
2. 【目录规范规划】：
   .evolution/
   ├── README.md               # 私有进化仓库说明
   ├── profile/                # 个人习惯、偏好设定、提示词注入与角色设定
   │   └── user_habits.yaml    # 习惯配置文件
   ├── custom_skills/          # 个人孵化或定制的私有 Skill 库 (由 auto_router 优先索引)
   ├── obsidian_sync/          # Obsidian 知识库双向同步挂载点与映射配置
   │   └── config.json         # 知识库路径与同步规则
   ├── secrets/                # 隐私密钥与本地凭据 (彻底隔离不入公网)
   └── journal/                # 经验复盘、实战教训与迭代日记
3. 【引导与自动化】：
   - 首次使用引导：支持自动检测并向用户发起进化引导；
   - 自动初始化私有 Git 仓库（可选绑定 GitHub / Gitee 私有仓库远端）；
   - 自动检测并挂载本地 Obsidian 知识库 (如 D:\\YourVault)。
"""

import os
import sys
import json
import argparse
import subprocess
from pathlib import Path
from typing import Dict, Any, Optional

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
EVOLUTION_DIR = SKILL_ROOT / ".evolution"
GITIGNORE_FILE = SKILL_ROOT / ".gitignore"

DEFAULT_OBSIDIAN_CANDIDATES = [
    Path.home() / "ObsidianVault",   # 通用家目录变体，不绑盘符
    Path.home() / "Documents" / "Obsidian Vault",
    Path.home() / "Obsidian",
]


def ensure_gitignore_guard() -> bool:
    """
    核验根目录 .gitignore 是否已将 .evolution/ 严密守卫
    """
    if not GITIGNORE_FILE.exists():
        GITIGNORE_FILE.write_text(".evolution/\n*.private.*\n.sendkey\n", encoding="utf-8")
        return True

    content = GITIGNORE_FILE.read_text(encoding="utf-8", errors="ignore")
    if ".evolution/" not in content and ".evolution" not in content:
        with open(GITIGNORE_FILE, "a", encoding="utf-8") as f:
            f.write("\n# Private Evolution Vault\n.evolution/\n*.private.*\n.sendkey\n")
        print("[OK] 已向 .gitignore 写入 .evolution/ 隔离守卫")
    return True


def _git_run(args, cwd):
    """执行一条 git 命令并给出人可读的失败原因；不抛异常。

    返回 (ok, detail)。detail 只取 stderr 的最后一行，避免把整段输出塞进 JSON。
    """
    try:
        res = subprocess.run(
            ["git"] + list(args),
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
    except Exception as e:  # git 不存在 / 超时 / 权限
        return False, "git %s 无法执行: %s" % (args[0], e)
    if res.returncode == 0:
        return True, ""
    lines = (res.stderr or res.stdout or "").strip().splitlines()
    tail = lines[-1].strip() if lines else ""
    return False, "git %s 失败 (rc=%d)%s" % (
        args[0], res.returncode, ("：" + tail[:200]) if tail else ""
    )


def _git_out(args, cwd):
    """执行 git 并返回 (ok, stdout)：用于需要读输出的判定（status --porcelain）。

    _git_run 刻意只回 stderr 最后一行，拿不到 stdout；判断「工作区是否干净」
    必须看 stdout，所以单独给一个读输出的入口。
    """
    try:
        res = subprocess.run(
            ["git"] + list(args), cwd=str(cwd),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", timeout=60,
        )
    except Exception as e:
        return False, "git %s 无法执行: %s" % (args[0], e)
    if res.returncode != 0:
        return False, (res.stderr or res.stdout or "").strip()
    return True, res.stdout or ""


def _ensure_private_git(private_remote):
    """首次初始化私有仓库：init → add → commit → remote，逐步校验。

    任一步失败即返回 ok=False（已创建的文件保留，重跑 --init 会走校验路径补齐）。
    """
    ok, why = _git_run(["init", "-b", "main"], EVOLUTION_DIR)
    if not ok:
        return False, "Git 初始化未完成：" + why

    return _finish_private_git(private_remote)


def _finish_private_git(private_remote):
    """补齐必要步骤（幂等）：暂存 → 首个提交 → 挂载远端。任一步失败即 ok=False。

    单独拆出来的理由：`.git` 存在但缺首个提交/缺 origin 的重试路径必须能真的补齐。
    旧实现只做只读校验，却对着使用者写「重新执行 --init 即可补齐」——而 --init 走的
    正是那条只读分支，于是首次初始化失败后永远补不上（评审实测的死循环）。
    """
    # 私有层里有两类东西绝不能进 Git：凭据目录，和向导自己写下的访问令牌。
    # 用仓库本地的 info/exclude（不进提交、也不改上游 .gitignore）。
    try:
        _excl = EVOLUTION_DIR / ".git" / "info" / "exclude"
        _excl.parent.mkdir(parents=True, exist_ok=True)
        _have = _excl.read_text(encoding="utf-8") if _excl.exists() else ""
        _need = [x for x in ("secrets/", "obsidian_sync/config.json") if x not in _have]
        if _need:
            _excl.write_text((_have + ("" if not _have or _have.endswith("\n") else "\n")
                              + "\n".join(_need) + "\n"), encoding="utf-8")
    except Exception:
        pass

    # 只暂存向导自己负责的内容：`git add -A` 会把 secrets/ 里的凭据、以及用户之后
    # 随手放进 .evolution 的任何文件一起提交进私有库——那不是本向导的写域。
    _owned = ("README.md", "profile", "custom_skills", "obsidian_sync", "journal")
    # 只对**实际存在**的路径做 add / diff / commit：把不存在的路径交给
    # `git commit -- <paths>` 会直接报 `pathspec ... did not match`，把一次健康的
    # 重跑判成初始化失败。
    def _trackable(_p):
        if _p.is_file():
            return True
        if _p.is_dir():
            # 空目录 git 不跟踪：把它写进 pathspec 会得到 "did not match"。
            return any(_x.is_file() for _x in _p.rglob("*"))
        return False

    # 提交面只认「本轮自己写入的明确文件」：把目录交给 `git commit -- <dir>` 会把
    # 目录里用户的未暂存改动一起带上，且索引里没有条目时整次 commit 直接失败。
    _had_head, _ = _git_run(["rev-parse", "--verify", "HEAD"], EVOLUTION_DIR)
    _files = [x for x in ("README.md", "profile/user_habits.yaml")
              if (EVOLUTION_DIR / x).is_file()]
    if _had_head:
        # 已有首个提交：这条路径（重跑 --init、或仅补绑远端）只补远端，**绝不
        # add / commit**。用「文件是否已在 HEAD」过滤不够——只要有一次 add 落进索引，
        # 用户对 README / 习惯配置的日常编辑就会被当成「初始化内容」提交掉
        # （评审实测：重跑一次就多出一个 commit，内容全是用户的改动）。
        _files = []
    for _rel in _files:
        ok, why = _git_run(["add", "--", _rel], EVOLUTION_DIR)
        if not ok:
            return False, "Git 初始化未完成（暂存失败）：" + why
    # info/exclude 只挡未跟踪文件；已跟踪/已暂存的凭据必须从索引里摘掉。
    # `-f` 是必需的：文件已在索引里且与 HEAD 不同时，`git rm --cached` 会拒绝执行，
    # 而忽略返回值会让「以为摘掉了、其实还在索引里」一路走到提交。
    for _rel in ("secrets", "obsidian_sync/config.json"):
        ok, why = _git_run(
            ["rm", "-r", "-f", "--cached", "--ignore-unmatch", "--", _rel],
            EVOLUTION_DIR)
        if not ok:
            return False, "Git 初始化未完成（未能从索引移除凭据路径）：" + why
    if not _had_head and not _files:
        return False, "Git 初始化未完成（没有可提交的初始化文件）"

    head_ok, _ = _git_run(["rev-parse", "--verify", "HEAD"], EVOLUTION_DIR)
    # 只认「自有路径里已暂存的差异」：未跟踪文件（如用户放进 secrets/ 的凭据）
    # 不该把仓库判成脏；用户自己 git add 的其它文件也必须留在暂存区、不被本向导带走。
    st_ok, st_out = _git_out(["diff", "--cached", "--name-only", "--"] + _files, EVOLUTION_DIR)
    dirty = bool((st_out or "").strip()) if st_ok else True
    commit_ok, commit_why = True, ""
    # 已有首个提交时**无条件**跳过提交：这条路径只补远端。否则一旦
    # `git diff --cached` 失败（st_ok=False），会落进下面的 `git commit --`（无
    # pathspec），把用户已暂存的任何内容一起提交掉（评审实测提交数 1→2）。
    if _had_head or (head_ok and st_ok and not dirty):
        # 已有有效 HEAD 且没有待提交的初始化内容：**不要再调 commit**。
        # 否则「没有东西可提交」的 rc≠0 会和真正的提交失败混在一起，
        # 而工作区恰好干净时又会把真实失败读成「沿用已有提交」。
        msg = "已创建独立私有 Git 仓库（沿用已有提交）"
    else:
        # 带 pathspec：只提交自有路径，用户已暂存的其它文件仍留在暂存区。
        commit_ok, commit_why = _git_run(
            ["commit", "-m", "chore: init private evolution vault", "--"] + _files,
            EVOLUTION_DIR
        )
        head_ok, _ = _git_run(["rev-parse", "--verify", "HEAD"], EVOLUTION_DIR)
        if not head_ok:
            return False, "Git 初始化未完成（没有首个提交）：" + (commit_why or "commit 未产生提交")
        if not commit_ok:
            return False, "Git 初始化未完成（提交失败）：" + (commit_why or "commit 返回非零")
        msg = "已成功创建独立私有 Git 仓库并完成初始化提交"

    if private_remote:
        # 幂等挂载：重跑 --init 时 origin 可能已存在（URL 相同就沿用、不同就改写）。
        # 直接 `remote add` 会因 "origin already exists" 失败，让补绑远端永远做不成。
        # 必须用 _git_out：_git_run 成功时只返回空字符串，拿它比 URL 会恒不相等，
        # 于是「URL 相同」也总是走 set-url（多余写操作，并掩盖真实比较）。
        url_ok, cur_url = _git_out(["remote", "get-url", "origin"], EVOLUTION_DIR)
        if url_ok and (cur_url or "").strip() == private_remote.strip():
            msg += "，远端 origin 已挂载: " + private_remote
        elif url_ok:
            ok, why = _git_run(["remote", "set-url", "origin", private_remote], EVOLUTION_DIR)
            if not ok:
                # 失败文案里绝不能残留「已成功创建…并完成初始化提交」：那会让调用方
                # 读到「初始化成功」，而远端其实没挂上。
                return False, "远端挂载失败（origin 改写未成功）：" + why
            msg += "，已将远端 origin 指向: " + private_remote
        else:
            ok, why = _git_run(["remote", "add", "origin", private_remote], EVOLUTION_DIR)
            if not ok:
                return False, "远端挂载失败（origin 未挂载）：" + why
            msg += "，已挂载远端私有仓库: " + private_remote
    return True, msg


def _verify_private_git(private_remote):
    """重试路径：`.git` 存在不等于仓库可用——缺首个提交/缺 origin 都要当场补齐。"""
    return _finish_private_git(private_remote)


def init_evolution_structure(
    obsidian_path: Optional[str] = None,
    private_remote: Optional[str] = None,
    online_url: Optional[str] = None,
    access_token: Optional[str] = None
) -> Dict[str, Any]:
    """
    创建并初始化 .evolution 私有进化工作区 (支持本地路径、在线知识库URL与密钥)
    """
    ensure_gitignore_guard()

    subdirs = [
        EVOLUTION_DIR / "profile",
        EVOLUTION_DIR / "custom_skills",
        EVOLUTION_DIR / "obsidian_sync",
        EVOLUTION_DIR / "secrets",
        EVOLUTION_DIR / "journal",
    ]
    for sd in subdirs:
        sd.mkdir(parents=True, exist_ok=True)

    # 1. 写入 README.md
    readme_path = EVOLUTION_DIR / "README.md"
    if not readme_path.exists():
        readme_path.write_text("""# 个人私有进化知识库 (Private Evolution Vault)

本目录由 auto-skills 的双轨进化机制自动创建，用于承载属于用户自己的个性化进化资产。

## 目录职能：
- `profile/`: 存放个人工作偏好、代码风格、口癖、常用模板与专属规则；
- `custom_skills/`: 存放你自己编写或孵化的私有 Skill（受 auto_router.py 优先解析寻址）；
- `obsidian_sync/`: 与本地 Obsidian 知识库 (如 D:\\YourVault) 的同步双向映射区；
- `secrets/`: 本地专用凭据 (API Keys, Token, 敏感配置)；
- `journal/`: 历史研发任务复盘日志与经验总结。

## 安全与隔离保证：
上级根目录的 `.gitignore` 已包含 `.evolution/`，上游主仓库更新 (`git pull origin main`) 时
绝不会覆盖或破坏你的个人进化资产，也不会被意外 push 到公共开源仓库中！
""", encoding="utf-8")

    # 2. 写入默认 profile
    profile_file = EVOLUTION_DIR / "profile" / "user_habits.yaml"
    if not profile_file.exists():
        profile_file.write_text("""# 用户个人偏好与习惯配置 (User Habits & Directives)
general:
  preferred_language: "zh-CN"
  code_style: "clean, minimal, standard-library-first, yagni"
  fast_path_enabled: true
security:
  anti_refusal_authorized_mode: true
  auto_red_team_guard: true
obsidian:
  auto_sync_on_closeout: true
""", encoding="utf-8")

    # 3. 配置 obsidian_sync (支持本地路径、在线知识库URL与访问密钥，均可留空，自动探测最优同步方式)
    # target_obsidian 必须在 try 之前就有值：正常路径（auto_detect 成功）过去不赋值，
    # 后面 status 里一读它就 UnboundLocalError——`--init` 正常执行时会直接崩掉。
    target_obsidian = None
    obsidian_cfg_ok = True
    obsidian_error = ""
    try:
        from obsidian_bridge import auto_detect_obsidian_env, save_config as save_obs_config
        obs_cfg = auto_detect_obsidian_env(
            explicit_vault=obsidian_path,
            explicit_online_url=online_url,
            explicit_token=access_token
        )
        # 写盘失败不能当成功：配置没落盘时，后面所有同步都按旧配置跑。
        if not save_obs_config(obs_cfg):
            obsidian_cfg_ok = False
            obsidian_error = "保存 Obsidian 配置失败（配置未落盘，同步会按旧配置运行）"
        _vp = (obs_cfg or {}).get("vault_path") or ""
        target_obsidian = Path(_vp) if _vp else None
    except ValueError as e:
        # 显式指定的路径非法：报错、**不写配置**——写下去等于把已有好配置覆盖成空。
        obsidian_cfg_ok = False
        obsidian_error = str(e)
        target_obsidian = None
    except Exception as e:
        obsidian_cfg_ok = False
        obsidian_error = "%s: %s" % (type(e).__name__, e)
        target_obsidian = None
        if obsidian_path:
            target_obsidian = Path(obsidian_path)
        else:
            for c in DEFAULT_OBSIDIAN_CANDIDATES:
                if c.exists():
                    target_obsidian = c
                    break

        obsidian_cfg = EVOLUTION_DIR / "obsidian_sync" / "config.json"
        obs_cfg = {
            "version": "2.0",
            "enabled": True,
            "vault_path": str(target_obsidian) if target_obsidian else "",
            "online_url": online_url or "",
            "access_token": access_token or "",
            "sync_mode": "local_folder" if target_obsidian else "standalone_vault",
            "sync_folders": ["skills", "workflows", "knowledge", "prompts"],
            "tag_filter": ["#skill", "#workflow", "#prompt"]
        }
        # 兜底分支里的写盘同样可能失败（只读卷/权限不足）：不能让它把
        # 「返回 incomplete 状态」变成未捕获的 PermissionError。
        try:
            obsidian_cfg.parent.mkdir(parents=True, exist_ok=True)
            obsidian_cfg.write_text(json.dumps(obs_cfg, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
        except Exception as _we:
            obsidian_error = (obsidian_error + " | " if obsidian_error else "") + \
                "兜底配置写盘失败: %s: %s" % (type(_we).__name__, _we)

    # 4. 初始化独立私有 git 仓库
    # 口径：init / add / commit / remote 都是必要步骤，任一失败即「未完成」；
    # 已创建的文件一律保留，重跑 --init 会先核对有效仓库与首个提交再补齐。
    is_git = (EVOLUTION_DIR / ".git").exists()
    if is_git:
        git_ok, git_msg = _verify_private_git(private_remote)
    else:
        git_ok, git_msg = _ensure_private_git(private_remote)

    status = {
        "evolution_dir": str(EVOLUTION_DIR),
        "status": "ready" if (git_ok and obsidian_cfg_ok) else "incomplete",
        "git_ok": git_ok,
        "git_status": git_msg,
        "obsidian_config_ok": obsidian_cfg_ok,
        "obsidian_error": obsidian_error,
        "obsidian_vault": str(target_obsidian) if target_obsidian else "未检测到，可后续手动指定",
        "subdirs": [d.name for d in subdirs]
    }
    return status


def check_evolution_status() -> Dict[str, Any]:
    """
    检查当前私有进化工作区状态
    """
    if not EVOLUTION_DIR.exists():
        return {
            "initialized": False,
            "message": "尚未建立私有进化仓库，可通过 python scripts/init_evolution_vault.py --init 启动首次引导"
        }

    cfg_file = EVOLUTION_DIR / "obsidian_sync" / "config.json"
    obs_info = {}
    if cfg_file.exists():
        try:
            obs_info = json.loads(cfg_file.read_text(encoding="utf-8"))
        except Exception:
            pass

    has_git = (EVOLUTION_DIR / ".git").exists()
    custom_skills = []
    cs_dir = EVOLUTION_DIR / "custom_skills"
    if cs_dir.exists():
        custom_skills = [d.name for d in cs_dir.iterdir() if d.is_dir()]

    return {
        "initialized": True,
        "evolution_dir": str(EVOLUTION_DIR),
        "has_private_git": has_git,
        "obsidian_vault": obs_info.get("vault_path", "未绑定"),
        "custom_skills_count": len(custom_skills),
        "custom_skills": custom_skills
    }


def main():
    parser = argparse.ArgumentParser(description="auto-skills 个人私有进化仓库与双轨隔离初始化向导")
    parser.add_argument("--init", action="store_true", help="执行私有进化仓库初始化与目录规划")
    parser.add_argument("--obsidian", help="指定绑定的本地 Obsidian 知识库路径 (如 D:\\YourVault，可留空)")
    parser.add_argument("--online-url", help="指定在线知识库 URL (如 https://your-wiki.example.com，可留空)")
    parser.add_argument("--access-token", help="指定在线知识库访问密钥 / Bearer Token (可留空)")
    parser.add_argument("--remote", help="指定远端私有 Git 仓库 URL (如 git@github.com:user/my-skills-vault.git)")
    parser.add_argument("--status", action="store_true", help="查看当前私有进化状态")

    args = parser.parse_args()

    if args.status:
        st = check_evolution_status()
        print(json.dumps(st, ensure_ascii=False, indent=2))
        sys.exit(0)

    if args.init or not EVOLUTION_DIR.exists():
        print("[*] 正在为当前环境建立双轨隔离的个人私有进化空间 (.evolution)...")
        st = init_evolution_structure(
            obsidian_path=args.obsidian,
            private_remote=args.remote,
            online_url=args.online_url,
            access_token=args.access_token
        )
        print(json.dumps(st, ensure_ascii=False, indent=2))
        if st.get("status") != "ready":
            print("\n[FAIL] 私有进化目录已创建，但初始化未全部完成，不能算成功："
                  "git_ok=%s obsidian_config_ok=%s"
                  % (st.get("git_ok"), st.get("obsidian_config_ok")), file=sys.stderr)
            print("       已创建的文件全部保留；排查后重新执行 "
                  "`python scripts/init_evolution_vault.py --init` 即可补齐。", file=sys.stderr)
            sys.exit(1)
        print("\n✅ 私有进化仓库规划与初始化完成！")
        print("💡 提示：你的个性化经验与 Obsidian 知识库将沉淀在 .evolution/ 独立轨道中；上游公开库拉取更新时绝不覆盖！")
        sys.exit(0)
    else:
        st = check_evolution_status()
        print(json.dumps(st, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
