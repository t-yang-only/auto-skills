#!/usr/bin/env python3
"""核对声明成员数与分发目录数。缺失或重复的锚点必须人工修复。"""
from __future__ import annotations

import argparse
import os
import re
import stat
import tempfile
from pathlib import Path

if __package__:
    from .runtime_io import configure_cli_streams, is_link_stat, strict_tool_registry
else:
    from runtime_io import configure_cli_streams, is_link_stat, strict_tool_registry

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = ROOT / "tools" / "registry.json"

# 省略第 4 列表示目录内外的全部声明成员。tools 只计算随仓分发的目录。
RULES = [
    ("SKILL.md", "路由表声明 ", " 个成员"),
    ("SKILL.md", "随仓提供 ", " 个工具目录", "tools"),
    ("README.md", "路由表声明 ", " 个成员"),
    ("README.md", "随仓提供 ", " 个工具目录", "tools"),
    ("references/capability-map.md", "路由表声明 ", " 个成员"),
    ("references/capability-map.md", "随仓提供 ", " 个工具目录", "tools"),
]


def dir_count():
    """把清单与实际分发目录逐项核对，不递归统计工具自己的依赖。"""
    registry = strict_tool_registry(_read_document(REGISTRY).decode("utf-8-sig"))
    count, tools = registry.get("tools_count"), registry.get("tools")
    if type(count) is not int or not isinstance(tools, dict) or len(tools) != count:
        raise ValueError("tools/registry.json 的目录数量与注册条目不一致")
    names = set()
    for folder in REGISTRY.parent.iterdir():
        if folder.name.startswith((".", "_")):
            continue
        item = folder.lstat()
        if is_link_stat(item):
            raise ValueError("工具清单不支持链接")
        if not stat.S_ISDIR(item.st_mode):
            continue
        info = tools.get(folder.name)
        if not isinstance(info, dict):
            raise ValueError("实际工具目录与登记项目不一致")
        try:
            skill = (folder / "SKILL.md").lstat()
        except FileNotFoundError:
            present = False
        else:
            if not stat.S_ISREG(skill.st_mode) or skill.st_nlink != 1 or is_link_stat(skill):
                raise ValueError("工具入口须为独立普通文件")
            present = True
        if info.get("has_skill_md", present) is not present:
            raise ValueError("工具入口与登记项目不一致")
        names.add(folder.name)
    if names != tools.keys():
        raise ValueError("实际工具目录与登记项目不一致")
    return count


def member_count():
    if __package__:
        from .skill_catalog import MEMBERS
    else:
        from skill_catalog import MEMBERS
    return len(MEMBERS)


def actual_count():
    """保留旧接口。成员数不包含本机动态安装的私有技能。"""
    return member_count()


def _read_document(path):
    info = path.lstat()
    if (not path.is_relative_to(ROOT) or path.resolve() != path or not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1 or getattr(info, "st_reparse_tag", None)):
        raise ValueError("文档必须是项目内的独立普通文件")
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("文档发生变化")
        return stream.read()


def _replace(path, content):
    before = path.lstat()
    mode = stat.S_IMODE(before.st_mode)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(name, mode)
        after = path.lstat()
        if (not os.path.samestat(before, after) or before.st_mtime_ns != after.st_mtime_ns
                or before.st_size != after.st_size or after.st_nlink != 1):
            raise ValueError("写入期间文档发生变化")
        os.replace(name, path)
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


def _publish(originals, planned):
    """Recheck each replacement. Restore earlier writes only if they still contain our bytes."""
    for rel, old in originals.items():
        if _read_document(ROOT / rel) != old:
            raise ValueError("核对期间文档已修改")
    written = {}
    try:
        for rel, body in planned.items():
            raw = body.encode("utf-8")
            if raw != originals[rel]:
                if _read_document(ROOT / rel) != originals[rel]:
                    raise ValueError("核对期间文档已修改")
                _replace(ROOT / rel, raw)
                written[rel] = raw
    except BaseException:
        partial = False
        for rel, raw in reversed(written.items()):
            try:
                if _read_document(ROOT / rel) == raw:
                    _replace(ROOT / rel, originals[rel])
                else:
                    partial = True
            except (OSError, ValueError):
                partial = True
        if partial:
            print("[WARN] 有文件在更新期间被修改或无法恢复，请核对变更后重新运行 --check")
        raise


def sync(apply=False):
    """返回 (待改数字个数, 明细)。先验证所有位置，再按文件原子替换。"""
    counts = {None: member_count(), "tools": dir_count(), "rules": len(RULES)}
    originals, planned = {}, {}
    details = []
    for rule in RULES:
        rel, prefix, suffix = rule[:3]
        basis = rule[3] if len(rule) == 4 else None
        if len(rule) not in (3, 4) or basis not in counts:
            raise ValueError("未知计数基准")
        if rel not in originals:
            originals[rel] = _read_document(ROOT / rel)
            planned[rel] = originals[rel].decode("utf-8")
        pattern = re.compile(re.escape(prefix) + r"([0-9]+)" + re.escape(suffix))
        hits = pattern.findall(planned[rel])
        context = prefix + "…" + suffix
        expected = counts[basis]
        if len(hits) != 1:
            details.append(("MISS" if not hits else "DUP", rel, context, len(hits), 1))
        elif hits[0] != str(expected):
            details.append(("FIX", rel, context, hits[0], expected))
            match = pattern.search(planned[rel])
            start, end = match.span(1)
            planned[rel] = planned[rel][:start] + str(expected) + planned[rel][end:]

    changed = sum(item[0] == "FIX" for item in details)
    if apply and changed and changed == len(details):
        _publish(originals, planned)
    return changed, details


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="只检查，发现差异返回 1")
    parser.add_argument("--dry-run", action="store_true", help="同 --check")
    args = parser.parse_args()
    check = args.check or args.dry_run
    try:
        changed, details = sync(apply=not check)
        print("声明成员 %d，随仓目录 %d，核对 %d 处" % (member_count(), dir_count(), len(RULES)))
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        print("[ERROR] 无法核对文档或目录清单 (%s)" % type(exc).__name__)
        return 1
    for kind, rel, context, old, new in details:
        print(f"[{kind}] {rel} {context}    {old} → {new}")
    if changed != len(details):
        print("锚点缺失或重复，未写入任何文档")
        return 1
    if check and changed:
        return 1
    print(f"已更新 {changed} 处" if changed else "文档与清单一致")
    return 0


if __name__ == "__main__":
    configure_cli_streams()
    raise SystemExit(main())
