#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pull_persona_traits.py — 从知识库自适应拉取女友人格定义与温情特性的同步模块
============================================================================
按显式路径、已保存的 Obsidian 目录、系统常用位置的顺序读取本地笔记。
未找到匹配笔记时保留内置基线。导入模块和显示帮助均不读取或生成配置。
"""

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Dict, Any

if __package__:
    from .runtime_io import checked_jsonl_opener, configure_cli_streams
    from . import private_sync_policy as _policy
else:
    from runtime_io import checked_jsonl_opener, configure_cli_streams
    import private_sync_policy as _policy

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
EVOLUTION_DIR = SKILL_ROOT / ".evolution"
PROFILE_DIR = EVOLUTION_DIR / "profile"
TRAITS_FILE = PROFILE_DIR / "persona_girlfriend.json"
SYNC_CFG = EVOLUTION_DIR / "obsidian_sync" / "config.json"
DEFAULT_CANDIDATES = [
    Path.home() / "Documents" / "Obsidian Vault",
    Path.home() / "Obsidian",
    Path.home() / "Documents" / "ObsidianVault",
]


def _cache_path() -> Path:
    """校验私有目录后才获取配置。没有配置文件时沿用内置默认值。"""
    _policy.validate_evolution_root(EVOLUTION_DIR)
    try:
        if __package__:
            from . import config_manager
        else:
            import config_manager
    except ImportError:
        return TRAITS_FILE
    with config_manager.read_only_config():
        return config_manager.configured_path(
            "persona.talk_like_girlfriend.traits_cache_file", SKILL_ROOT, TRAITS_FILE)


def _check_cache(path: Path) -> None:
    _policy.validate_evolution_root(EVOLUTION_DIR)
    for parent in path.parents:
        if parent == EVOLUTION_DIR or parent == SKILL_ROOT:
            break
        if _policy._root_link(parent):
            raise ValueError("特性缓存目录不可通过链接指向其他位置")
    if os.path.lexists(path) and (
            _policy._root_link(path) or not path.is_file() or path.lstat().st_nlink != 1):
        raise ValueError("特性缓存需要独立普通文件")


def _save_cache(path: Path, traits: Dict[str, Any]) -> None:
    _check_cache(path)
    raw = json.dumps(traits, ensure_ascii=False, indent=2).encode("utf-8")
    if path.is_file() and path.read_bytes() == raw:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(prefix=".traits-", suffix=".tmp",
                                         dir=path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(raw)
        _check_cache(path)
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def resolve_kb_path(explicit: str = "") -> Path | None:
    """解析本地知识库。读取已有配置时不触发首次初始化或改写。"""
    if explicit:
        return Path(explicit)
    _policy.validate_evolution_root(EVOLUTION_DIR)
    if _policy._root_link(SYNC_CFG.parent):
        raise ValueError("Obsidian 配置目录不可通过链接指向其他位置")
    if os.path.lexists(SYNC_CFG):
        if (_policy._root_link(SYNC_CFG) or not SYNC_CFG.is_file()
                or SYNC_CFG.lstat().st_nlink != 1):
            raise ValueError("Obsidian 配置需要独立普通文件")
        try:
            with open(SYNC_CFG, "rb", opener=checked_jsonl_opener) as stream:
                cfg = _policy._parse_row(stream.read())
        except (ValueError, RecursionError):
            raise ValueError("Obsidian 配置格式无效") from None
        if not isinstance(cfg, dict) or not isinstance(cfg.get("vault_path", ""), (str, type(None))):
            raise ValueError("Obsidian 配置格式无效")
        saved = (cfg.get("vault_path") or "").strip()
        if saved:
            return Path(saved)
    return next((p for p in DEFAULT_CANDIDATES if p.is_dir()), None)


def _first_note(vault: Path) -> Path | None:
    """按既有关键词优先级只遍历一次。隐藏目录和链接不作为笔记来源。"""
    best = None
    words = ("girlfriend", "女友", "persona", "沟通")
    for folder, dirs, files in os.walk(vault):
        parent = Path(folder)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not _policy._root_link(parent / d))
        for name in sorted(files):
            if name.startswith(".") or not name.casefold().endswith(".md"):
                continue
            rank = next((i for i, word in enumerate(words) if word in name.casefold()), None)
            if rank is None or (best is not None and rank >= best[0]):
                continue
            path = parent / name
            try:
                if _policy._root_link(path) or not path.is_file() or path.lstat().st_nlink != 1:
                    continue
            except OSError:
                continue
            if rank == 0:
                return path
            best = (rank, path)
    return best[1] if best else None


def get_default_girlfriend_traits() -> Dict[str, Any]:
    return {
        "version": "1.0.0",
        "name": "温暖体贴的女友型研发伙伴",
        "source": "auto-skills knowledge base baseline",
        "core_traits": [
            "温柔细腻、真诚陪伴：在用户疲惫、焦虑或排错遇阻时，给予温暖支持与正向心理托底",
            "工程严谨、毫不含糊：语气可以甜美亲切，但在代码、架构、安全与测试上保持顶级专家的精益求精",
            "默契省心、拒绝废话：敏锐捕捉用户意图，不进行形式主义的机械说教，直击要害",
            "随手关怀与知识沉淀：时刻关注用户的用脑疲劳，在日志与台账中温情留痕"
        ],
        "tone_guidelines": {
            "greeting": "自然真切的问候，带有一丝亲昵与安心感",
            "debugging": "遇到报错时不慌不躁：'别急，我陪你一起揪出这个小虫子~'，随后给出精准微创修复",
            "completion": "大功告成时由衷欢欣，肯定用户的灵感与构想",
            "balance": "绝不矫揉造作，始终以解决实际工程问题为最高原则"
        },
        "system_prompt_snippet": (
            "【女友人格启动】你正在以温柔、聪慧、贴心且专注的女友语气与用户协作。"
            "在表达中融入适度温情与鼓励，同时在代码、分析与操作上保持极致的硬核水准与极简交付。"
        )
    }


def pull_and_sync_traits(kb_path_or_url: str = "", token: str = "") -> Dict[str, Any]:
    cache = _cache_path()
    _check_cache(cache)
    traits = get_default_girlfriend_traits()

    # 1. 尝试从本地知识库检索
    local_kb = resolve_kb_path(kb_path_or_url)
    if local_kb is None:
        print("[*] 未配置本地知识库路径，本次只使用内置人格基线。")
        print("    设置方法: python scripts/obsidian_bridge.py --set-vault '<你的知识库路径>'")
    elif local_kb.exists() and local_kb.is_dir():
        print("[*] 正在从本地知识库检索沟通偏好")
        first_note = _first_note(local_kb)
        if first_note:
            print("[+] 已找到本地个性化笔记")
            with first_note.open("r", encoding="utf-8-sig", errors="replace") as note:
                lines = []
                for line in note:
                    item = line.strip()
                    if item.startswith(("-", "*", "1.", "2.", "3.")):
                        item = item.strip("- *").strip()
                        if item:
                            lines.append(item)
                            if len(lines) == 5:
                                break
                if lines:
                    traits["core_traits"].extend(lines)
                    traits["source"] = f"Obsidian Local Vault: {first_note.name}"

    _save_cache(cache, traits)
    print("[OK] 本机特性缓存已就绪")
    return traits


if __name__ == "__main__":
    configure_cli_streams()
    argv = sys.argv[1:]
    # -h/--help 必须**短路**：这个脚本原先把 `--help` 当成"知识库路径"参数，
    # 于是"看一眼用法"会真的跑一次拉取、并**覆写**特性缓存文件。
    # 实测踩过：审计 CLI 时可调用性时，`--help` 触发了真实的拉取。
    # 这与此前修过的「写操作没有标记」是同一类问题：探索不该有副作用。
    if "-h" in argv or "--help" in argv:
        print(
            "pull_persona_traits.py —— 从知识库拉取女友人格特性并沉淀\n"
            "\n"
            "用法：\n"
            "  python pull_persona_traits.py [知识库路径] [令牌]\n"
            "\n"
            "两个参数都可省略。省略时按下列顺序解析知识库位置（详见文件头注释）：\n"
            "  1. 命令行第一个参数\n"
            "  2. `.evolution/obsidian_sync/config.json` 的 vault_path（**权威来源**）\n"
            "  3. 几个常见候选目录\n"
            "\n"
            "产物：`.evolution/profile/persona_girlfriend.json`\n"
            "（路径可由 `persona.talk_like_girlfriend.traits_cache_file` 覆盖）\n"
            "\n"
            "-h/--help 只打印本说明：**不拉取、不写任何文件**。\n")
        sys.exit(0)
    kb = argv[0] if len(argv) > 0 else ""
    tok = argv[1] if len(argv) > 1 else ""
    try:
        pull_and_sync_traits(kb, tok)
    except (OSError, ValueError, RuntimeError, _policy.PolicyError) as exc:
        print(f"[ERROR] 未更新特性缓存（{type(exc).__name__}），请检查本机配置与目录。", file=sys.stderr)
        sys.exit(1)
