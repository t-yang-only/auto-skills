#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
init_evolution_vault.py — 初始化本机个人进化目录及独立 Git 仓库。

执行 --init 时创建缺少的目录和文件，保留已有配置、暂存与历史。
可显式绑定私有远端。这里不执行推送，候选内容通过 sync_evolution.py --plan 查看。
工作目录中可以有本机凭据和知识库设置，这些文件不在自动同步范围内。
"""

import sys
import json
import argparse
from pathlib import Path
from typing import Dict, Any, Optional

if __package__:
    from .runtime_io import configure_cli_streams
    from . import private_sync_policy as policy
else:
    from runtime_io import configure_cli_streams
    import private_sync_policy as policy

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
EVOLUTION_DIR = SKILL_ROOT / ".evolution"
GITIGNORE_FILE = SKILL_ROOT / ".gitignore"


def ensure_gitignore_guard() -> bool:
    """
    核验根目录 .gitignore 是否已将 .evolution/ 严密守卫
    """
    if not GITIGNORE_FILE.exists():
        GITIGNORE_FILE.write_text(".evolution/\n*.private.*\n.sendkey\n", encoding="utf-8")
        return True

    content = GITIGNORE_FILE.read_text(encoding="utf-8", errors="ignore")
    rules = {ln.strip() for ln in content.splitlines()}
    if not rules.intersection({".evolution", ".evolution/", "/.evolution", "/.evolution/"}):
        with open(GITIGNORE_FILE, "a", encoding="utf-8") as f:
            f.write("\n# Private Evolution Vault\n.evolution/\n*.private.*\n.sendkey\n")
        print("[OK] 已向 .gitignore 写入 .evolution/ 隔离守卫")
    return True


def _ensure_private_git(private_remote):
    """首次创建 main，后续可以重新运行 --init 补齐未完成的步骤。"""
    return _finish_private_git(private_remote, create=True)


def _finish_private_git(private_remote, *, create=False):
    """首次提交仅包含向导文件。已有 HEAD 时保留工作树、暂存区和全部历史。"""
    try:
        with policy.repository_lock(EVOLUTION_DIR):
            if not policy._check_root(EVOLUTION_DIR):
                if not create:
                    return False, "未找到独立私有仓库"
                policy._git(EVOLUTION_DIR, "init", "-b", "main")
            return _finish_locked(private_remote)
    except (OSError, policy.PolicyError) as exc:
        why = str(exc) if isinstance(exc, policy.PolicyError) else "local-io"
        return False, "私有仓库初始化未完成（%s）" % why


def _finish_locked(private_remote):
    if policy._reference(EVOLUTION_DIR, "HEAD"):
        msg = "已沿用私有仓库及既有提交"
    else:
        if __package__:
            from .private_repo import _ensure_gitignore
        else:
            from private_repo import _ensure_gitignore
        scope = policy.load_scope(EVOLUTION_DIR)
        staged_guard = policy._git(EVOLUTION_DIR, "diff", "--cached", "--name-only", "-z",
                                   "--no-renames", "--", ".gitignore")[1]
        if not staged_guard and not _ensure_gitignore(EVOLUTION_DIR):
            return False, "未能建立私有库忽略规则"
        plan = policy.inspect(EVOLUTION_DIR, scope, tracked=False)
        owned = (".gitignore", "README.md", "profile/user_habits.yaml")
        plan.selected = {k: v for k, v in plan.selected.items() if k in owned}
        if not plan.selected:
            return False, "没有通过审核的初始化文件，已有暂存内容未改动"
        result = policy.commit(EVOLUTION_DIR, plan, "chore: init private evolution vault")
        if not result["ok"] or not result["committed"]:
            return False, "私有仓库首个提交未完成（%s）" % (result["reason"] or "empty")
        msg = "私有仓库初始化提交已完成"

    if private_remote is not None:
        url = private_remote.strip()
        if not url or url.startswith("-") or "\n" in url or "\r" in url:
            return False, "远端地址格式无效，未修改绑定"
        rc, current = policy._git(EVOLUTION_DIR, "config", "--local", "--get-all",
                                  "remote.origin.url", allow=(0, 1))
        if not rc and len(current.splitlines()) != 1:
            return False, "已有多个远端地址，未自动更改"
        if rc or current.rstrip(b"\r\n") != url.encode("utf-8"):
            policy._git(EVOLUTION_DIR, "remote", "add" if rc else "set-url", "origin", url)
        policy._origin(EVOLUTION_DIR)
        msg += "，已挂载私有远端 origin"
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
    subdirs = [
        EVOLUTION_DIR / "profile",
        EVOLUTION_DIR / "custom_skills",
        EVOLUTION_DIR / "obsidian_sync",
        EVOLUTION_DIR / "secrets",
        EVOLUTION_DIR / "journal",
    ]
    try:
        policy.validate_evolution_root(EVOLUTION_DIR)
        if any(policy._root_link(sd) for sd in subdirs):
            raise policy.PolicyError("evolution-child-link")
    except (policy.PolicyError, OSError) as exc:
        return {"status": "incomplete", "git_ok": False, "obsidian_config_ok": False,
                "error": str(exc) if isinstance(exc, policy.PolicyError) else "evolution-unavailable"}
    ensure_gitignore_guard()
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

## 同步范围
根目录的 .gitignore 将本目录排除在上游仓库之外。私有库同步使用独立的文件清单，
凭据、配置及运行状态留在本机。执行 python scripts/sync_evolution.py --plan
可在不连接远端的情况下预览范围与排除原因。
""", encoding="utf-8")

    # 2. 写入默认 profile
    profile_file = EVOLUTION_DIR / "profile" / "user_habits.yaml"
    if not profile_file.exists():
        profile_file.write_text("""# 用户个人偏好与习惯配置 (User Habits & Directives)
general:
  preferred_language: "zh-CN"
  code_style: "clean, minimal, standard-library-first, yagni"
  fast_path_enabled: true
obsidian:
  auto_sync_on_closeout: true
""", encoding="utf-8")

    # 3. 重跑时沿用用户配置。探测或保存失败时保留旧文件，避免用默认值覆盖。
    target_obsidian = None
    obsidian_cfg_ok = True
    obsidian_error = ""
    try:
        if __package__:
            from . import obsidian_bridge as bridge
        else:
            import obsidian_bridge as bridge
        if bridge.CFG_PATH != EVOLUTION_DIR / "obsidian_sync" / "config.json":
            raise ValueError("Obsidian 与初始化向导的配置目录不一致")
        obs_cfg = bridge.configure_vault(obsidian_path, online_url, access_token)
        if obs_cfg.get("vault_path"):
            target_obsidian = Path(obs_cfg["vault_path"])
    except Exception as exc:
        obsidian_cfg_ok = False
        obsidian_error = "未能读取或保存 Obsidian 配置，请核对本地路径和原配置（%s）" % type(exc).__name__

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
    try:
        policy.validate_evolution_root(EVOLUTION_DIR)
    except policy.PolicyError as exc:
        return {"initialized": False, "error": str(exc), "message": "无法确认私有目录，请检查部署位置和链接。"}
    if not EVOLUTION_DIR.exists():
        return {
            "initialized": False,
            "message": "尚未建立私有进化仓库，可通过 python scripts/init_evolution_vault.py --init 启动首次引导"
        }

    if __package__:
        from .config_manager import _is_link_like
    else:
        from config_manager import _is_link_like

    obs_info = {}
    issues = {}
    reason, content = policy._disk_bytes(EVOLUTION_DIR, "obsidian_sync/config.json")
    if not reason:
        try:
            parsed = policy._parse_row(content)
            if not isinstance(parsed, dict) or any(
                    parsed.get(key) is not None and not isinstance(parsed[key], str)
                    for key in ("vault_path", "online_url", "access_token")):
                raise ValueError
            obs_info = parsed
        except (ValueError, RecursionError):
            issues["error"] = "invalid-obsidian-config"
    elif reason != "missing":
        issues["error"] = "obsidian-config-unavailable"

    git_dir = EVOLUTION_DIR / ".git"
    has_git = not _is_link_like(git_dir) and git_dir.exists()
    custom_skills = []
    cs_dir = EVOLUTION_DIR / "custom_skills"
    if not _is_link_like(cs_dir) and cs_dir.is_dir():
        custom_skills = sorted(
            d.name for d in cs_dir.iterdir()
            if not d.name.startswith(".") and not _is_link_like(d) and d.is_dir()
            and not _is_link_like(d / "SKILL.md") and (d / "SKILL.md").is_file()
        )

    return {
        "initialized": True,
        "evolution_dir": str(EVOLUTION_DIR),
        "has_private_git": has_git,
        "obsidian_vault": obs_info.get("vault_path", "未绑定") if isinstance(obs_info, dict) else "未绑定",
        "custom_skills_count": len(custom_skills),
        "custom_skills": custom_skills,
        **issues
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
        sys.exit(1 if st.get("error") else 0)

    if args.init:
        print("[*] 正在为当前环境建立双轨隔离的个人私有进化空间 (.evolution)...")
        st = init_evolution_structure(
            obsidian_path=args.obsidian,
            private_remote=args.remote,
            online_url=args.online_url,
            access_token=args.access_token
        )
        print(json.dumps(st, ensure_ascii=False, indent=2))
        if st.get("status") != "ready":
            print("\n[FAIL] 私有进化目录初始化未完成："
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
        if st.get("error"):
            sys.exit(1)


if __name__ == "__main__":
    json_output = ("--status" in sys.argv[1:] or "--init" not in sys.argv[1:]) and not any(
        flag in sys.argv[1:] for flag in ("-h", "--help"))
    configure_cli_streams(json_output=json_output)
    main()
