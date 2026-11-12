#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""knowledge_base.py — 本地知识库注册表与检索

用户可以定义任意多个**本地**知识库（Obsidian vault / 纯 markdown 目录 /
llm-wiki 结构），每个库有自己的名字、路径、类型与只读标记，其中一个作为默认库。

为什么要有这个模块：
    此前本地知识库只有一个 `vault_path`（存在 `.evolution/obsidian_sync/config.json`），
    而且只有「导入/导出」两条路——Agent 想从知识库里查点什么，仍然得自己
    去 grep 文件。本模块把「知识库」变成可定义的注册表，并补上检索能力。

用法：
    python scripts/knowledge_base.py list
    python scripts/knowledge_base.py add main "<路径>"
    python scripts/knowledge_base.py add notes "<路径>" --type markdown --readonly --desc "读书笔记"
    python scripts/knowledge_base.py use notes
    python scripts/knowledge_base.py remove notes
    python scripts/knowledge_base.py status
    python scripts/knowledge_base.py search "关键词" [--kb main] [--limit 20]
    python scripts/knowledge_base.py files [--kb main]

存储：`.evolution/knowledge_bases.json`（私有层，每台机器路径不同，不进公开库）。
首次运行时若该文件不存在、而 `.evolution/obsidian_sync/config.json` 里已有
`vault_path`，会自动把它收编为默认库 `main`——老安装升级后不需要重新配置。

**只读语义**：`readonly` 只影响本模块的写类动作（目前没有），检索与列举
永远只读。导入/导出仍归 `obsidian_bridge.py`，两者共用同一个 vault 路径。
"""
import argparse
import json
import os
import pathlib
import sys

for _s in ("stdout", "stderr"):
    try:
        getattr(sys, _s).reconfigure(encoding="utf-8")
    except Exception:
        pass

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
EVOLUTION_DIR = ROOT / ".evolution"
BRIDGE_CFG = EVOLUTION_DIR / "obsidian_sync" / "config.json"

KB_TYPES = ("obsidian", "markdown", "llm-wiki")

# 遍历时跳过的目录：这些目录里的 markdown 不是「知识内容」，
# 而且 .git/.evolution 体量大、扫进去会让检索慢到不可用。
SKIP_DIRS = frozenset((
    ".git", ".obsidian", ".trash", "node_modules", "__pycache__",
    ".dist", ".evolution", ".venv", "venv", ".idea", ".vscode",
))


def registry_path() -> pathlib.Path:
    """注册表位置。可用环境变量覆盖，仅用于测试隔离。"""
    env = os.environ.get("KNOWLEDGE_BASE_REGISTRY", "").strip()
    return pathlib.Path(env) if env else (EVOLUTION_DIR / "knowledge_bases.json")


def bridge_cfg_path() -> pathlib.Path:
    """obsidian_bridge 的配置文件位置。可用环境变量覆盖，仅用于测试隔离。"""
    env = os.environ.get("KNOWLEDGE_BASE_BRIDGE_CFG", "").strip()
    return pathlib.Path(env) if env else BRIDGE_CFG


def _empty() -> dict:
    return {"version": 1, "default": "", "bases": []}


def _norm(p: str) -> str:
    return str(pathlib.Path(p).expanduser().resolve())


def load_registry() -> dict:
    """读注册表；不存在时先尝试从 obsidian_bridge 的配置收编，再落盘。"""
    path = registry_path()
    reg = _empty()
    fresh = not path.is_file()
    if not fresh:
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                reg = loaded
        except Exception as e:
            # 解析失败不能静默当空表：否则下一次 save 会把用户定义的库整份抹掉。
            print("[WARN] 知识库注册表解析失败，按空表处理（原文件未覆盖）: %s" % e,
                  file=sys.stderr)
    reg["version"] = int(reg.get("version") or 1)
    reg["default"] = str(reg.get("default") or "")
    bases = reg.get("bases")
    reg["bases"] = bases if isinstance(bases, list) else []
    if fresh and _adopt_from_bridge(reg):
        save_registry(reg)
    return reg


def _adopt_from_bridge(reg: dict) -> bool:
    """把 obsidian_bridge 已配好的 vault_path 收编成默认库（一次性迁移）。"""
    cfgp = bridge_cfg_path()
    if reg["bases"] or not cfgp.is_file():
        return False
    try:
        cfg = json.loads(cfgp.read_text(encoding="utf-8"))
    except Exception:
        return False
    vp = str(cfg.get("vault_path") or "").strip()
    if not vp or not pathlib.Path(vp).is_dir():
        return False
    is_obs = (pathlib.Path(vp) / ".obsidian").is_dir()
    reg["bases"].append({
        "name": "main",
        "path": _norm(vp),
        "type": "obsidian" if is_obs else "markdown",
        "readonly": True,
        "desc": "从 obsidian_bridge 的 vault_path 自动收编",
    })
    reg["default"] = "main"
    return True


def save_registry(reg: dict) -> None:
    path = registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(reg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def find_kb(reg: dict, name: str = "") -> dict:
    """按名字取库；不给名字时取默认库（默认失效则退回第一个）。取不到返回 None。"""
    bases = reg.get("bases") or []
    if name:
        for kb in bases:
            if kb.get("name") == name:
                return kb
        return None
    want = reg.get("default") or ""
    for kb in bases:
        if kb.get("name") == want:
            return kb
    return bases[0] if bases else None


def iter_markdown(root: pathlib.Path):
    """遍历库内 markdown，剪掉 SKIP_DIRS 与隐藏目录。"""
    for dirpath, dirnames, filenames in os.walk(str(root)):
        dirnames[:] = sorted(d for d in dirnames
                             if d not in SKIP_DIRS and not d.startswith("."))
        for fn in sorted(filenames):
            if fn.lower().endswith((".md", ".markdown")):
                yield pathlib.Path(dirpath) / fn


def search(kb: dict, query: str, limit: int = 20):
    """按字面子串检索（不区分大小写）。返回 (hits, 扫描过的文件数)。

    字面匹配而不是正则/分词：知识库检索要的是「我知道那个词，它在哪」，
    正则表达式会让 `[` `(` 这类正常字符报错，分词在中文上又切不准。
    """
    root = pathlib.Path(kb["path"])
    q = query.lower()
    hits, scanned = [], 0
    for p in iter_markdown(root):
        scanned += 1
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if q in line.lower():
                hits.append((p.relative_to(root).as_posix(), i, line.strip()[:200]))
                if len(hits) >= limit:
                    return hits, scanned
    return hits, scanned


def _fmt_kb(kb: dict, reg: dict) -> str:
    mark = " *" if kb.get("name") == reg.get("default") else ""
    ro = "只读" if kb.get("readonly") else "可写"
    return "%-12s [%s/%s]%s  %s" % (
        kb.get("name", "?"), kb.get("type", "?"), ro, mark, kb.get("path", "?"))


# ---------------------------- 子命令 ----------------------------

def cmd_list(reg, args):
    if not reg["bases"]:
        print("（未定义任何知识库）")
        print("  添加: python scripts/knowledge_base.py add main \"<知识库目录>\"")
        return 0
    print("已定义 %d 个知识库（* = 默认）:" % len(reg["bases"]))
    for kb in reg["bases"]:
        print("  " + _fmt_kb(kb, reg))
        if kb.get("desc"):
            print("      %s" % kb["desc"])
    return 0


def cmd_add(reg, args):
    name = (args.name or "").strip()
    if not name:
        print("[ERROR] 库名不能为空", file=sys.stderr)
        return 2
    if any(c in name for c in " \t/\\:*?\"<>|"):
        print("[ERROR] 库名不能含空白或路径分隔符: %r" % name, file=sys.stderr)
        return 2
    if any(kb.get("name") == name for kb in reg["bases"]):
        print("[ERROR] 库名已存在: %s（先 remove 或换个名字）" % name, file=sys.stderr)
        return 2

    raw = (args.path or "").strip()
    if not raw:
        print("[ERROR] 必须给出知识库目录路径", file=sys.stderr)
        return 2
    p = pathlib.Path(raw).expanduser()
    if not p.exists():
        # 路径不存在必须拒绝：静默接受一个坏路径，之后每次检索都返回 0 条，
        # 使用者会以为「知识库里没有」而不是「路径配错了」。
        print("[ERROR] 路径不存在: %s" % p, file=sys.stderr)
        return 2
    if not p.is_dir():
        print("[ERROR] 不是目录: %s" % p, file=sys.stderr)
        return 2

    kb_type = (args.type or "").strip().lower()
    if kb_type and kb_type not in KB_TYPES:
        print("[ERROR] --type 只支持 %s" % " / ".join(KB_TYPES), file=sys.stderr)
        return 2
    if not kb_type:
        kb_type = "obsidian" if (p / ".obsidian").is_dir() else "markdown"

    kb = {
        "name": name,
        "path": _norm(raw),
        "type": kb_type,
        "readonly": bool(args.readonly),
        "desc": (args.desc or "").strip(),
    }
    reg["bases"].append(kb)
    if not reg.get("default"):
        reg["default"] = name
    save_registry(reg)
    print("[OK] 已添加知识库: %s" % _fmt_kb(kb, reg))
    print("     markdown 文件数: %d" % sum(1 for _ in iter_markdown(pathlib.Path(kb["path"]))))
    return 0


def cmd_remove(reg, args):
    name = (args.name or "").strip()
    kept = [kb for kb in reg["bases"] if kb.get("name") != name]
    if len(kept) == len(reg["bases"]):
        print("[ERROR] 没有这个库: %s" % name, file=sys.stderr)
        return 2
    reg["bases"] = kept
    if reg.get("default") == name:
        reg["default"] = kept[0]["name"] if kept else ""
        if reg["default"]:
            print("[*] 默认库切到: %s" % reg["default"])
    save_registry(reg)
    print("[OK] 已移除: %s（磁盘上的文件没有动）" % name)
    return 0


def cmd_use(reg, args):
    name = (args.name or "").strip()
    if not any(kb.get("name") == name for kb in reg["bases"]):
        print("[ERROR] 没有这个库: %s" % name, file=sys.stderr)
        return 2
    reg["default"] = name
    save_registry(reg)
    print("[OK] 默认知识库: %s" % name)
    return 0


def cmd_status(reg, args):
    if not reg["bases"]:
        print("（未定义任何知识库）")
        return 0
    print("知识库注册表: %s" % registry_path())
    print("默认库      : %s" % (reg.get("default") or "<未设置>"))
    print("")
    bad = 0
    for kb in reg["bases"]:
        p = pathlib.Path(kb.get("path", ""))
        exists = p.is_dir()
        if not exists:
            bad += 1
        print("  %s" % _fmt_kb(kb, reg))
        print("      路径存在: %s" % ("是" if exists else "**否（库不可用）**"))
        if exists:
            print("      markdown: %d 个文件" % sum(1 for _ in iter_markdown(p)))
    if bad:
        print("")
        print("[WARN] 有 %d 个库的路径不存在——检索会跳过它们，请修正路径后重试。" % bad)
        return 1
    return 0


def cmd_files(reg, args):
    kb = find_kb(reg, args.kb)
    if not kb:
        print("[ERROR] 没有可用的知识库（先 add）", file=sys.stderr)
        return 2
    root = pathlib.Path(kb["path"])
    if not root.is_dir():
        print("[ERROR] 库路径不存在: %s" % root, file=sys.stderr)
        return 2
    n = 0
    for p in iter_markdown(root):
        print(p.relative_to(root).as_posix())
        n += 1
        if args.limit and n >= args.limit:
            break
    print("\n(%s: 列出 %d 个)" % (kb["name"], n))
    return 0


def cmd_search(reg, args):
    kb = find_kb(reg, args.kb)
    if not kb:
        print("[ERROR] 没有可用的知识库（先 add）", file=sys.stderr)
        return 2
    root = pathlib.Path(kb["path"])
    if not root.is_dir():
        print("[ERROR] 库路径不存在: %s" % root, file=sys.stderr)
        return 2
    hits, scanned = search(kb, args.query, args.limit)
    print("检索 %r 于库 [%s]（扫描 %d 个文件）:" % (args.query, kb["name"], scanned))
    if not hits:
        # 「0 条」必须说清是「扫过了没有」，不是「没扫」。
        print("  未命中。")
        return 0
    for rel, lineno, line in hits:
        print("  %s:%d: %s" % (rel, lineno, line))
    print("\n(%d 条，上限 %d)" % (len(hits), args.limit))
    return 0


def main():
    ap = argparse.ArgumentParser(
        description="auto-skills 本地知识库注册表与检索",
        epilog="库配置存在 .evolution/knowledge_bases.json；导入/导出技能仍用 obsidian_bridge.py")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="列出已定义的知识库")

    p = sub.add_parser("add", help="定义一个新知识库")
    p.add_argument("name", help="库名（不含空白与路径分隔符）")
    p.add_argument("path", help="知识库目录的绝对路径")
    p.add_argument("--type", choices=KB_TYPES, default="",
                   help="库类型；省略时按是否含 .obsidian 自动判定")
    p.add_argument("--readonly", action="store_true", help="标记为只读库")
    p.add_argument("--desc", default="", help="一句话说明这个库放什么")

    p = sub.add_parser("remove", help="移除一个知识库（不动磁盘文件）")
    p.add_argument("name")

    p = sub.add_parser("use", help="设为默认知识库")
    p.add_argument("name")

    sub.add_parser("status", help="检查每个库的路径是否可用（只读）")

    p = sub.add_parser("files", help="列出库内 markdown 文件")
    p.add_argument("--kb", default="", help="库名；省略用默认库")
    p.add_argument("--limit", type=int, default=0, help="最多列出多少（0 = 全部）")

    p = sub.add_parser("search", help="在库内按字面关键词检索")
    p.add_argument("query")
    p.add_argument("--kb", default="", help="库名；省略用默认库")
    p.add_argument("--limit", type=int, default=20, help="最多返回多少条命中（默认 20）")

    a = ap.parse_args()
    reg = load_registry()
    handler = {
        "list": cmd_list, "add": cmd_add, "remove": cmd_remove, "use": cmd_use,
        "status": cmd_status, "files": cmd_files, "search": cmd_search,
    }[a.cmd]
    return handler(reg, a)


if __name__ == "__main__":
    sys.exit(main())
