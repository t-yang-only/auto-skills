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
    python scripts/knowledge_base.py review --project demo [--state approved] [--json]
    python scripts/knowledge_base.py vector-prune --project demo [--apply] [--json]
    python scripts/knowledge_base.py propose --project demo --title "检查方法" --dry-run < note.md
    python scripts/knowledge_base.py vector-status --project demo --json

存储：`.evolution/knowledge_bases.json`（私有层，每台机器路径不同，不进公开库）。
注册表缺失时可以读取 obsidian_bridge 的旧 vault_path。路由器查询不会持久化迁移。
本地目录的 readonly 标记描述笔记目录的访问意图。项目知识审批另存于独立目录。
"""
import argparse
import json
import os
import pathlib
import tempfile
import unicodedata
import stat
import sys

if __package__:
    from .runtime_io import configure_cli_streams, strict_json_load
else:
    from runtime_io import configure_cli_streams, strict_json_load

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
EVOLUTION_DIR = ROOT / ".evolution"
BRIDGE_CFG = EVOLUTION_DIR / "obsidian_sync" / "config.json"

KB_TYPES = ("obsidian", "markdown", "llm-wiki")

# 遍历时跳过的目录：这些目录里的 markdown 不是「知识内容」，
# 而且 .git/.evolution 体量大、扫进去会让检索慢到不可用。
SKIP_DIRS = frozenset((
    ".git", ".obsidian", ".trash", "node_modules", "__pycache__",
    ".dist", ".evolution", ".venv", "venv", ".idea", ".vscode", "secrets", "agent_word",
))


def _vault() -> pathlib.Path:
    if __package__:
        from . import private_sync_policy as policy
    else:
        import private_sync_policy as policy
    try:
        return policy.validate_evolution_root(EVOLUTION_DIR)
    except policy.PolicyError:
        raise RegistryError("无法验证私有目录，请核对入口和共享快照") from None


def registry_path() -> pathlib.Path:
    """注册表位置。可用环境变量覆盖，仅用于测试隔离。"""
    env = os.environ.get("KNOWLEDGE_BASE_REGISTRY", "").strip()
    return pathlib.Path(env) if env else (_vault() / "knowledge_bases.json")


def bridge_cfg_path() -> pathlib.Path:
    """obsidian_bridge 的配置文件位置。可用环境变量覆盖，仅用于测试隔离。"""
    env = os.environ.get("KNOWLEDGE_BASE_BRIDGE_CFG", "").strip()
    path = pathlib.Path(env) if env else _vault() / "obsidian_sync" / "config.json"
    if _is_link(path.parent):
        raise RegistryError("旧库配置目录不能是链接")
    return path


def _empty() -> dict:
    return {"version": 1, "default": "", "bases": []}


def _norm(p: str) -> str:
    return str(pathlib.Path(p).expanduser().resolve())


class RegistryError(ValueError):
    pass


def _is_link(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", None) in (0xA0000003, 0xA000000C)


def _plain_line(value):
    return isinstance(value, str) and not any(
        unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in value)


def _valid_name(name):
    return (_plain_line(name) and bool(name.strip()) and name not in (".", "..")
            and not any(c.isspace() or c in "/\\:*?\"<>|" for c in name))


def _registry_lock(path):
    if __package__:
        from .nm_register import FileMutex
    else:
        from nm_register import FileMutex
    if _is_link(path.parent):
        raise RegistryError("注册表目录不能是链接")
    path.parent.mkdir(parents=True, exist_ok=True)
    return FileMutex(path.with_name(path.name + ".lock"))


def _metadata(path):
    """Limit the registry and legacy bridge to independent local files."""
    st = path.lstat()
    if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or getattr(st, "st_reparse_tag", None)):
        raise RegistryError("注册表和旧库配置须为独立的普通文件")
    with path.open("r", encoding="utf-8-sig") as stream:
        if not os.path.samestat(st, os.fstat(stream.fileno())):
            raise RegistryError("读取期间注册表已变化，请重新执行")
        return stream.read()


def load_registry(*, persist_adoption=True) -> dict:
    """只在注册表缺失时收编旧库。损坏的注册表必须保留给用户修复。"""
    path = registry_path()
    if _is_link(path.parent) or _is_link(path):
        raise RegistryError("注册表和目录不能是链接")
    try:
        raw = _metadata(path)
    except FileNotFoundError:
        reg = _empty()
        if _adopt_from_bridge(reg) and persist_adoption:
            # A different process may have added libraries after our first read.
            with _registry_lock(path):
                if os.path.lexists(path):
                    return load_registry(persist_adoption=False)
                save_registry(reg)
        return reg
    try:
        reg = strict_json_load(raw)
    except (ValueError, RecursionError) as exc:
        raise RegistryError("注册表不是合法 JSON，原文件已保留") from exc
    if (not isinstance(reg, dict) or type(reg.get("version", 1)) is not int
            or reg.get("version", 1) != 1 or not isinstance(reg.get("bases"), list)
            or not _plain_line(reg.get("default", ""))):
        raise RegistryError("注册表版本或结构错误，原文件已保留")
    names = set()
    for kb in reg["bases"]:
        if (not isinstance(kb, dict) or not _valid_name(kb.get("name"))
                or kb["name"] in names or not _plain_line(kb.get("path"))
                or not pathlib.Path(kb["path"]).is_absolute()
                or not _plain_line(kb.get("desc", ""))
                or type(kb.get("readonly", False)) is not bool
                or kb.get("type", "markdown") not in KB_TYPES):
            raise RegistryError("库名、路径、类型或属性不合法，原文件已保留")
        names.add(kb["name"])
    reg.setdefault("version", 1)
    reg.setdefault("default", "")
    return reg


def _adopt_from_bridge(reg: dict) -> bool:
    """把 obsidian_bridge 已配好的 vault_path 收编成默认库（一次性迁移）。"""
    cfgp = bridge_cfg_path()
    if reg["bases"]:
        return False
    try:
        cfg = strict_json_load(_metadata(cfgp))
    except FileNotFoundError:
        return False
    except (ValueError, RecursionError) as exc:
        raise RegistryError("无法解析旧库配置，原文件已保留") from exc
    if not isinstance(cfg, dict) or not _plain_line(cfg.get("vault_path", "")):
        raise RegistryError("旧库配置格式错误，原文件已保留")
    vp = cfg.get("vault_path", "").strip()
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
    if _is_link(path.parent) or _is_link(path) or (path.is_file() and path.stat().st_nlink != 1):
        raise RegistryError("注册表不能是文件链接")
    data = (json.dumps(reg, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".catalog-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def find_kb(reg: dict, name: str = "") -> dict:
    """只访问指定库或有效的默认库。单库旧登记表可省略 default。"""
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
    if bases and (want or len(bases) != 1):
        raise RegistryError("默认库未设置或已失效。请用 --kb 指定目标库，或用 use 设置默认库")
    return bases[0] if bases else None


def iter_markdown(root: pathlib.Path):
    """遍历库内 markdown，剪掉 SKIP_DIRS 与隐藏目录。"""
    if _is_link(root):
        raise RegistryError("知识库根目录已变为链接，请重新确认库路径")
    def unable_to_scan(error):
        raise RegistryError("无法完整遍历知识目录，请核对路径与读取权限") from error

    for dirpath, dirnames, filenames in os.walk(str(root), followlinks=False, onerror=unable_to_scan):
        base = pathlib.Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if d.casefold() not in SKIP_DIRS
                             and not d.startswith(".") and _plain_line(d) and not _is_link(base / d))
        for fn in sorted(filenames):
            if fn.startswith(".") or not fn.lower().endswith((".md", ".markdown")):
                continue
            candidate = base / fn
            try:
                info = candidate.lstat()
            except FileNotFoundError:
                continue
            if (stat.S_ISREG(info.st_mode) and not getattr(info, "st_reparse_tag", None)
                    and info.st_nlink == 1 and _plain_line(fn)):
                yield candidate


def _excerpt(line: str, folded: str, position: int) -> str:
    """Keep the actual match in the preview, even after a length-changing case fold."""
    if len(line) > 200 and len(folded) != len(line):
        consumed = 0
        for index, char in enumerate(line):
            consumed += len(char.casefold())
            if consumed > position:
                position = index
                break
    start = min(max(position - 48, 0), max(len(line) - 198, 0))
    part = line[start:start+198]
    body = "".join(c for c in part if c == "\t" or c.isprintable()).strip()
    return ("…" if start else "") + body + ("…" if start + len(part) < len(line) else "")


def search(kb: dict, query: str, limit: int = 20):
    """按字面子串检索（不区分大小写）。返回 (hits, 扫描过的文件数)。

    字面匹配而不是正则/分词：知识库检索要的是「我知道那个词，它在哪」，
    正则表达式会让 `[` `(` 这类正常字符报错，分词在中文上又切不准。
    """
    root = pathlib.Path(kb["path"])
    q = unicodedata.normalize("NFC", query).casefold()
    hits, scanned = [], 0
    for p in iter_markdown(root):
        try:
            st = p.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                continue
            with p.open(encoding="utf-8-sig", errors="replace") as stream:
                if not os.path.samestat(st, os.fstat(stream.fileno())):
                    continue
                scanned += 1
                for i, line in enumerate(stream, 1):
                    line = unicodedata.normalize("NFC", line.rstrip("\r\n"))
                    folded = line.casefold()
                    pos = folded.find(q)
                    if pos >= 0:
                        excerpt = _excerpt(line, folded, pos)
                        hits.append((p.relative_to(root).as_posix(), i, excerpt))
                        if len(hits) >= limit:
                            return hits, scanned
        except FileNotFoundError:
            continue
        except OSError as error:
            raise RegistryError("有笔记无法读取，请核对权限后再检索") from error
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
    if not _valid_name(name):
        print("[ERROR] 库名不能含空白、控制字符或路径分隔符", file=sys.stderr)
        return 2
    if not _plain_line(args.desc) or not _plain_line(args.path):
        print("[ERROR] 路径与描述必须为单行文本", file=sys.stderr)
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
    file_count = sum(1 for _ in iter_markdown(pathlib.Path(kb["path"])))
    reg["bases"].append(kb)
    if len(reg["bases"]) == 1:
        reg["default"] = name
    save_registry(reg)
    print("[OK] 已添加知识库: %s" % _fmt_kb(kb, reg))
    print("     markdown 文件数: %d" % file_count)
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
    invalid_default = False
    try:
        find_kb(reg)
    except RegistryError as error:
        print("[WARN] " + str(error), file=sys.stderr)
        invalid_default = True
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
        print("[WARN] 有 %d 个库的路径不存在，请修正路径后重试。" % bad)
    return 1 if bad or invalid_default else 0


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
    print("检索库 [%s]（已扫描 %d 个文件）" % (kb["name"], scanned))
    if not hits:
        # 「0 条」必须说清是「扫过了没有」，不是「没扫」。
        print("  未命中。")
        return 0
    for rel, lineno, line in hits:
        print("  %s:%d: %s" % (rel, lineno, line))
    print("\n(%d 条，上限 %d)" % (len(hits), args.limit))
    return 0


def _add_entry_commands(sub, read_only):
    def command(name, description):
        p = sub.add_parser(name, help=description, allow_abbrev=False)
        p.add_argument("--project", required=True, help="项目短标识，同名项目共享审核队列")
        p.add_argument("--json", action="store_true", help="输出结构化结果")
        return p

    p = command("review", "查看本项目的待审或已批准条目")
    p.add_argument("--state", choices=("pending", "approved"), default="pending")
    p.add_argument("--id", help="仅按完整条目标识显示正文")
    p.add_argument("--query", help="限定标题或正文中的字面关键词")
    p.add_argument("--after", help="从上页的 next_after 标识继续查看，不与 --id 同用")
    p.add_argument("--limit", type=int, default=20)
    p = command("audit", "只读检查知识状态和审批中断，默认仅显示计数与问题类别")
    p.add_argument("--id", help="只核查一个完整的条目标识")
    p.add_argument("--show-ids", action="store_true", help="按页列出本项目可核实的问题标识，不显示正文")
    p.add_argument("--after", help="配合 --show-ids 从上页 next_after 继续")
    p.add_argument("--limit", type=int, help="配合 --show-ids，每页 1 到 100 条，默认 20")
    command("vector-status", "只读查看向量接口、已批准条目数和本地索引状态")
    if read_only:
        return
    p = command("vector-prune", "查看本项目各模型的失效索引行，默认只预览")
    p.add_argument("--apply", action="store_true", help="仅移除本项目本地失效向量，保留知识条目")
    p = command("propose", "从标准输入读取一条可复用的结论，默认进入待审区")
    p.add_argument("--title", required=True, help="简短标题")
    p.add_argument("--source", default="manual", help="来源标签或相对文档路径")
    p.add_argument("--kind", default="fact", help="fact / decision / procedure / lesson / preference")
    p.add_argument("--dry-run", action="store_true", help="检验内容并报告重复情况，不落盘")
    p.add_argument("--reopen", action="store_true", help="重新提交已拒绝或已撤回内容，仍需审核")
    for name, label in (("approve", "批准待审条目"), ("reject", "拒绝待审条目"),
                        ("revoke", "撤回已批准条目，停止检索")):
        review = command(name, label)
        review.add_argument("id", help="完整条目标识")
        review.add_argument("--expected-digest", help="要求仍为 review --json 显示的完整版本摘要")


def _entry_command(args):
    if __package__:
        from . import knowledge_entries as ke
    else:
        import knowledge_entries as ke
    try:
        store = ke.KnowledgeStore()
        if args.cmd == "propose":
            # Avoid putting the note into command history, usage statistics or error output.
            if sys.stdin.isatty():
                raise ke.KnowledgeError("请通过标准输入发送一条 UTF-8 笔记")
            if hasattr(sys.stdin, "buffer"):
                text = sys.stdin.buffer.read(ke.MAX_BYTES + 1).decode("utf-8-sig")
            else:
                text = sys.stdin.read(ke.MAX_TEXT + 1)
            result = store.propose(project=args.project, title=args.title, kind=args.kind, text=text,
                                   source=args.source, dry_run=args.dry_run, reopen=args.reopen)
        elif args.cmd == "audit":
            result = store.audit(args.project, ident=args.id, show_ids=args.show_ids,
                                 limit=args.limit, after=args.after)
        elif args.cmd == "review":
            result = store.review_page(args.project, args.state, ident=args.id, query=args.query,
                                       limit=args.limit, after=args.after)
        elif args.cmd in ("vector-status", "vector-prune"):
            if __package__:
                from . import vector_store
            else:
                import vector_store
            if args.cmd == "vector-status":
                result = vector_store.status(store, args.project)
            else:
                result = vector_store.prune(store, args.project, apply=args.apply)
        else:
            result = store.transition(args.project, args.id, args.cmd, expected_digest=args.expected_digest)
    except (ke.KnowledgeError, OSError, TimeoutError, UnicodeError) as exc:
        message = str(exc) if isinstance(exc, ke.KnowledgeError) else "无法读写知识条目，请检查编码、文件或占用情况"
        code = exc.code if isinstance(exc, ke.KnowledgeError) else "storage_error"
        print(json.dumps({"error": message, "code": code}, ensure_ascii=False) if args.json else "[ERROR] " + message,
              file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif args.cmd == "review":
        print(f"{result['project']}  {result['state']}  共 {result['count']} 条")
        for record in result["entries"]:
            print(f"{record['id']}  [{record['kind']}] {record['title']}  ({record['source']})")
            if "text" in record:
                print(record["text"])
                print(f"版本摘要  {record['digest']}")
        if result["next_after"]:
            print(f"继续查看请保持筛选条件，使用 --after {result['next_after']}")
    elif args.cmd == "audit":
        counts = result["counts"]
        print(f"{result['project']}  待审 {counts['pending']} 条  已批准 {counts['approved']} 条  "
              f"已拒绝 {counts['rejected']} 条  已撤回 {counts['revoked']} 条")
        for label, key in (("当前项目", "issues"), ("无法验证归属", "unverified")):
            for reason, count in sorted(result[key].items()):
                print(f"  {label}  {reason}  {count}")
        if args.show_ids:
            print(f"本项目可核实的问题条目共 {result['affected_count']} 条")
            for entry in result["entries"]:
                print(f"  {entry['id']}  {', '.join(entry['issues'])}")
            if result["next_after"]:
                print(f"继续查看请使用 --show-ids --after {result['next_after']}")
        if not result["ok"]:
            print("检查未修改文件。请保留原件，核对版本与审核状态后再操作。")
    elif args.cmd == "vector-prune":
        label = "已清理" if args.apply else "仅预览，添加 --apply 可清理"
        print(f"{result['project']}  失效 {result['stale_count']} 条  移除 {result['removed']} 条  {label}")
    elif args.cmd == "vector-status":
        print(f"{result['project']}  已批准 {result['approved_count']} 条  "
              f"向量接口 v{result['api_version']}  本地索引记录 {result['indexed_count']} 条  "
              f"失效 {result['stale_count']} 条  损坏 {result['invalid_count']} 条")
        for item in result["partitions"]:
            print(f"  {item['model_id']}  {item['dimension']} 维  最新 {item['current_count']} 条  "
                  f"缺失 {item['missing_count']} 条  失效 {item['stale_count']} 条  "
                  f"损坏 {item['invalid_count']} 条")
        if result["invalid_count"]:
            print("请核对模型版本和维数，再用 sync_index 对相应分区重新生成损坏的向量。")
    else:
        print(f"{result['action']}  {result['id']}")
        if result.get("different_fields"):
            print("保留已有版本。不同字段为 " + "、".join(result["different_fields"]))
        if result.get("preserved_pending"):
            print("已保留不同版本的本机草稿。核对后可用原草稿内容和 --reopen 恢复待审。")
    return 1 if args.cmd == "audit" and not result["ok"] else 0


def main(*, read_only=False):
    ap = argparse.ArgumentParser(
        description="auto-skills 本地知识库注册表与检索",
        epilog="库配置存在 .evolution/knowledge_bases.json；导入/导出技能仍用 obsidian_bridge.py")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="列出已定义的知识库")

    if not read_only:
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

    _add_entry_commands(sub, read_only)
    a = ap.parse_args()
    if a.cmd in ("propose", "review", "audit", "approve", "reject", "revoke", "vector-status", "vector-prune"):
        return _entry_command(a)
    handler = {
        "list": cmd_list, "add": cmd_add, "remove": cmd_remove, "use": cmd_use,
        "status": cmd_status, "files": cmd_files, "search": cmd_search,
    }[a.cmd]
    mutating = a.cmd in ("add", "remove", "use")
    if read_only and mutating:
        print("[ERROR] 此入口仅供查询，请通过 knowledge_base.py 执行更改", file=sys.stderr)
        return 2
    if a.cmd == "search" and (not a.query.strip() or a.limit < 1):
        print("[ERROR] 搜索词不能为空，--limit 必须为正数", file=sys.stderr)
        return 2
    if a.cmd == "files" and a.limit < 0:
        print("[ERROR] --limit 不得为负数", file=sys.stderr)
        return 2
    try:
        if mutating:
            with _registry_lock(registry_path()):
                return handler(load_registry(persist_adoption=False), a)
        return handler(load_registry(persist_adoption=not read_only and a.cmd == "list"), a)
    except (RegistryError, OSError, TimeoutError, UnicodeError) as exc:
        msg = str(exc) if isinstance(exc, RegistryError) else "读取或保存失败，请检查文件、编码和占用情况"
        print("[ERROR] " + msg, file=sys.stderr)
        return 2


if __name__ == "__main__":
    configure_cli_streams(json_output="--json" in sys.argv[1:])
    sys.exit(main())
