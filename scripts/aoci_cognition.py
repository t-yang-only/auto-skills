#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
aoci_cognition.py — AOCI-CODE 全局认知地图调度器、索引治理与生命周期中枢
=============================================================================
功能：
1. 项目认知状态探查 (probe / status)：
   - 自动度量项目规模，判定是否达到建立 AOCI 认知索引的门槛 (eligible / below_threshold / unknown)；
   - 检查目标项目是否已存在 Volume-first 认知资产 (aoci.txt, aoci.meta.txt, aoci.code.txt)；
2. AOCI 骨架初始化 (init)：
   - 为达标项目一键生成规范的 Volume-first 认知索引骨架与 Meta 标签字典约束；
3. FRAS 认知草稿生成 (draft)：
   - 提取受管源码列表，生成标准 FRAS (Function | Relations | API | Non-obvious constraints) 初始候选模板；
4. 认知索引校验 (verify)：
   - 验证 Root/Meta/Code 的卷头和全量 FRAS 记录的本地结构；
5. auto_router 联动感知：
   - 为路由规划阶段提供非阻塞的认知感知与待办建议。
"""

import argparse
import json
import os
import re
import sys
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

if __name__ == "__main__":
    sys.dont_write_bytecode = True

SELF_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SELF_DIR.parent

# 包调用与直接执行都只使用配套版本的枚举和文件发布逻辑。
if __package__:
    from . import aoci_inventory as inv
    from .runtime_io import publish_new_file
else:
    if str(SELF_DIR) not in sys.path:
        sys.path.insert(0, str(SELF_DIR))
    import aoci_inventory as inv
    from runtime_io import publish_new_file


_HEADERS = {
    "aoci.meta.txt": "#AOCI-META-VOLUME: 1",
    "aoci.code.txt": "#AOCI-CODE-VOLUME: 1",
    "aoci.txt": "#AOCI-ROOT-MANIFEST: 1",
}


def _get_cognition_config() -> Dict[str, Any]:
    """索引操作只读配置。缺少配置时不创建或修复任何文件。"""
    try:
        if __package__:
            from . import config_manager
        else:
            import config_manager
        with config_manager.read_only_config():
            cfg = config_manager.get_value("cognition", {})
        return cfg if isinstance(cfg, dict) else {}
    except (AttributeError, ImportError, OSError, ValueError):
        return {}


def _scope_options(cfg: Dict[str, Any]) -> Dict[str, Any]:
    scope = cfg.get("scope")
    if not isinstance(scope, dict):
        scope = {}
    return {"extra_extensions": scope.get("extra_source_extensions"),
            "extra_excludes": scope.get("extra_excludes")}


def _scan(root: Path, cfg: Dict[str, Any]) -> Tuple[List[Path], str]:
    return inv.scan_source_files(root, **_scope_options(cfg))


def _lines(path: Path) -> Iterator[str]:
    """逐行解码，过长或格式损坏时拒绝将其视为有效索引。"""
    with inv.open_plain(path) as (stream, _):
        number = 0
        while raw := stream.readline(65537):
            if len(raw) > 65536:
                raise ValueError("单行超过 64 KiB")
            encoding = "utf-8" if number else "utf-8-sig"
            yield raw.decode(encoding).rstrip("\r\n")
            number += 1


def _header_ok(path: Path) -> bool:
    try:
        rows = _lines(path)
        try:
            return next(rows, "") == _HEADERS[path.name]
        finally:
            rows.close()
    except (OSError, ValueError):
        return False


def is_aoci_initialized(project_root: Path) -> bool:
    """初始化要求三个普通卷均带有正确的首行标识。完整结构另由 verify 检查。"""
    return all(_header_ok(project_root / name) for name in _HEADERS)


def _entry_count(root: Path) -> int:
    return sum(1 for line in _lines(root / "aoci.code.txt")
               if line.strip() and not line.startswith(("#", "===")))


def read_project_cognition_status(project_root: Optional[Path] = None) -> Dict[str, Any]:
    """只读查询项目的 AOCI 认知状态。"""
    root = inv.resolve_project_root(str(project_root) if project_root else None)
    initialized = is_aoci_initialized(root)

    cfg = _get_cognition_config()
    thresholds = cfg.get("thresholds", {})
    files, auth = _scan(root, cfg)
    metrics = inv.calculate_metrics(files, root)
    scale_status, reasons = inv.evaluate_thresholds(metrics, thresholds)
    if auth == "unavailable":
        reasons = ["无法获取 Git 文件清单，未扫描被忽略的路径"]

    code_entries_count = 0
    if initialized:
        try:
            code_entries_count = _entry_count(root)
        except (OSError, ValueError):
            initialized = False

    return {
        "project_root": str(root),
        "initialized": initialized,
        "scale_status": scale_status,
        "reasons": reasons,
        "metrics": metrics,
        "scan_authority": auth,
        "code_entries_count": code_entries_count,
        "volumes": {
            "root": inv.plain_file(root / "aoci.txt"),
            "meta": inv.plain_file(root / "aoci.meta.txt"),
            "code": inv.plain_file(root / "aoci.code.txt"),
            "database": inv.plain_file(root / "aoci.database.txt"),
        }
    }


def _create(path: Path, content: str) -> None:
    """只发布完整的新文件。已有同名文件时由系统原子拒绝，不截断用户内容。"""
    fd, tmp = tempfile.mkstemp(prefix=".aoci-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        publish_new_file(tmp, path)
    except BaseException:
        with suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def init_aoci_volumes(project_root: Path, project_name: Optional[str] = None, locale: str = "zh-CN") -> Dict[str, Any]:
    """
    为目标项目创建 Volume-first AOCI 规范骨架。
    幂等安全：已有正式资产时不强制覆盖。
    """
    root = inv.resolve_project_root(str(project_root))
    proj_name = project_name or root.name

    root_file = root / "aoci.txt"
    meta_file = root / "aoci.meta.txt"
    code_file = root / "aoci.code.txt"

    if not all(value.strip() and value.isprintable() and len(value) <= 256 for value in (proj_name, locale)):
        raise ValueError("项目名和语种必须是单行文本")
    for name in _HEADERS:
        path = root / name
        if os.path.lexists(path) and not _header_ok(path):
            raise ValueError("已有卷不是正常的索引文件，请先备份并核查")

    created = []
    contents = {}

    # 1. 创建 aoci.txt (Root)
    if not root_file.exists():
        root_content = (
            "#AOCI-ROOT-MANIFEST: 1\n"
            "#Format-Version: cognition-volumes/v1\n"
            f"#Locale: {locale}\n"
            f"#Project: {proj_name}\n"
            "#Global-Invariants: -\n"
            "#Volume: id=meta kind=meta path=aoci.meta.txt format=meta-v1 depends=- state=enabled\n"
            "#Volume: id=code kind=code path=aoci.code.txt format=object-fras-v2 depends=meta state=enabled\n"
        )
        contents["aoci.txt"] = root_content

    # 2. 创建 aoci.meta.txt (Meta)
    if not meta_file.exists():
        meta_content = (
            "#AOCI-META-VOLUME: 1\n"
            "#Object-Protocol: repository-cognition-object/v2\n"
            "#FRAS-Discipline: 2\n"
            "#FRAS-v2-Limits-Authority: machine-contract\n"
            "#S-Admission: non-inferable-and-error-preventing\n"
            "#S配额: C9-8<=600 C7-4<=200 C3-1<=50\n"
            "#Object-Kinds: code=file database=table\n"
            "#Canonical-Tag-Authoring: compact A+B+C+[D]+E\n"
            "#[Tag dictionary: code]\n"
            "#A Layer: C-共享基础 E-入口边界 A-应用编排 D-领域逻辑 K-算法计算 M-中间件 P-持久化 I-集成适配 R-运行基础 L-库与SDK F-声明配置 O-运维交付 T-测试验证 S-文档规范 X-开发工具 Z-其他\n"
            "#B Module: G-跨域通用 U-用户交互 B-核心业务 D-数据状态 I-身份权限 N-网络协议 M-消息事件 S-安全隐私 C-配置策略 O-可观测性 R-可靠性恢复 P-性能资源 W-流程调度 A-分析智能 H-硬件设备 L-本地化 V-构建发布 Q-质量保障 E-扩展插件 Z-其他\n"
            "#C Importance: 9-最高 8-很高 7-高 6-较高 5-中等 4-较低 3-低 2-很低 1-最低\n"
            "#E Scale: L-大>400 M-中200-400 S-小100-200 T-微<100\n"
        )
        contents["aoci.meta.txt"] = meta_content

    # 3. 创建 aoci.code.txt (Code)
    if not code_file.exists():
        code_content = "#AOCI-CODE-VOLUME: 1\n\n"
        contents["aoci.code.txt"] = code_content

    # 先发布各子卷，最后发布清单。中断后重试只补缺失文件。
    for name in _HEADERS:
        if name in contents:
            try:
                _create(root / name, contents[name])
                created.append(name)
            except FileExistsError:
                if not _header_ok(root / name):
                    raise
    if not is_aoci_initialized(root):
        raise ValueError("索引文件未就绪")
    return {
        "project_root": str(root),
        "created": created,
        "status": "ready"
    }


def generate_draft_fras(project_root: Path) -> Dict[str, Any]:
    """生成受管源码对象的初始 FRAS 候选草稿行，辅助 Agent 快速展开认知。"""
    root = inv.resolve_project_root(str(project_root))
    cfg = _get_cognition_config()
    files, authority = _scan(root, cfg)
    if authority == "unavailable":
        raise ValueError("无法获得可靠的源文件范围")

    dir_groups: Dict[str, List[Path]] = {}
    for f in files:
        if f.name.startswith(("#", "===")):
            continue
        try:
            with inv.open_plain(f) as (stream, _):
                if b"\0" in stream.read(8192):
                    continue
        except OSError:
            continue
        rel_dir = os.path.relpath(f.parent, str(root)).replace("\\", "/")
        dir_groups.setdefault(rel_dir, []).append(f)

    draft_lines: List[str] = []
    draft_lines.append("#AOCI-CODE-VOLUME: 1\n")

    for dir_path in sorted(dir_groups.keys()):
        heading = f"==={dir_path}===" if dir_path != "." else "===.==="
        draft_lines.append(f"\n{heading}")
        for fp in sorted(dir_groups[dir_path], key=lambda x: x.name):
            # 基础标签推断：默认 C(共享基础) G(跨域通用) 5(中等) S(小规模)
            fn = fp.name
            draft_lines.append(f"{fn}[CG5S]: F:待核实职责 | R:- | A:- | S:-")

    draft_content = "\n".join(draft_lines) + "\n"
    return {
        "project_root": str(root),
        "total_files": sum(map(len, dir_groups.values())),
        "status": "draft_only",
        "draft_content": draft_content
    }


_TAG = re.compile(r"^(.+)\[[A-Za-z0-9]+\]:\s*(F:.*)$")


def _relative(text: str) -> bool:
    return (text.isprintable() and ":" not in text and "\\" not in text
            and all(part not in ("", ".", "..") for part in text.split("/")))


def _code_problem(line: str, directory: str, seen: set) -> Optional[str]:
    match = _TAG.fullmatch(line)
    if not match or not _relative(match[1]) or "/" in match[1]:
        return "文件名或标签无效"
    # 每条记录必须依次包含功能、关系、接口和约束。引用中允许普通竖线。
    fields = re.split(r"\|\s*(?=[RAS]:)", match[2])
    if len(fields) != 4 or any(not value.startswith(key + ":") or not value[2:].strip()
                               for key, value in zip("FRAS", fields)):
        return "FRAS 结构不完整"
    identity = (directory.casefold(), match[1].casefold())
    if identity in seen:
        return "同一对象重复登记"
    seen.add(identity)
    return None


def verify_cognition_assets(project_root: Path) -> Tuple[bool, List[str]]:
    """校验每一行的本地卷格式，不执行外部服务或声明源码已完成对齐。"""
    root = inv.resolve_project_root(str(project_root))
    issues = []
    for name, expected in _HEADERS.items():
        path = root / name
        if not inv.plain_file(path):
            issues.append(f"{name} 缺失或不是普通文件")
            continue
        seen = set()
        directory = "."
        n = 0
        try:
            for n, line in enumerate(_lines(path), 1):
                problem = None
                if n == 1:
                    if line != expected:
                        problem = "首行标识无效"
                elif line.startswith("#AOCI-"):
                    problem = "存在重复或冲突的卷头"
                elif name != "aoci.code.txt" or not line.strip() or line.startswith("#"):
                    continue
                elif line.startswith("==="):
                    directory = line[3:-3]
                    if not line.endswith("===") or (directory != "." and not _relative(directory)):
                        problem = "分组目录无效"
                else:
                    problem = _code_problem(line, directory, seen)
                if problem:
                    issues.append(f"{name} 第 {n} 行：{problem}")
                    break
            if not n:
                issues.append(f"{name} 内容为空")
        except (OSError, ValueError):
            issues.append(f"{name} 读取失败，请核对文件类型、编码和行长")
    return not issues, issues


def check_project_cognition_need(project_root: Optional[Path] = None, *,
                                 quick: bool = False) -> Optional[Dict[str, Any]]:
    """
    供 auto_router 等核心调度器调用的轻量级感知接口。
    已建档时返回标记。缺少索引且达到阈值时返回建档建议，否则返回 None。
    quick=True 只判断是否应提示，lower_bound 表示累计到达标时的实测下界。
    """
    cfg = _get_cognition_config()
    mode = cfg.get("mode", "advisory")
    if mode == "off":
        return None

    try:
        root = inv.resolve_project_root(str(project_root) if project_root else None)
        if is_aoci_initialized(root):
            result = {"has_cognition": True, "project_root": str(root)}
            if not quick:
                result["code_entries_count"] = _entry_count(root)
            return result
        thresholds = cfg.get("thresholds") or {}
        if quick:
            files, authority = inv.iter_source_files(root, **_scope_options(cfg))
        else:
            files, authority = _scan(root, cfg)
        if authority == "unavailable":
            return None
        metrics = inv.calculate_metrics(files, root, stop_at=thresholds if quick else None)
        status, reasons = inv.evaluate_thresholds(metrics, thresholds)
        if status == "eligible":
            result = {
                "has_cognition": False,
                "scale_status": status,
                "project_root": str(root),
                "reasons": reasons,
                "metrics": metrics,
                "recommendation": "项目规模已达中大型标准，建议建立 AOCI 认知索引 (python scripts/aoci_cognition.py init) 以建立全局认知地图。"
            }
            if quick:
                result["lower_bound"] = True
            return result
    except Exception:
        pass

    return None


def main(argv: Optional[List[str]] = None) -> int:
    """CLI 主入口，严格支持 --help 零副作用。"""
    parser = argparse.ArgumentParser(
        description="AOCI-CODE 项目认知索引管理中枢与规模探测器",
        epilog=(
            "示例：\n"
            "  python scripts/aoci_cognition.py probe               # 探测当前项目规模与建索阈值\n"
            "  python scripts/aoci_cognition.py status              # 查看项目 AOCI 认知资产状态\n"
            "  python scripts/aoci_cognition.py init                # 为达标项目初始化 AOCI 骨架文件\n"
            "  python scripts/aoci_cognition.py draft               # 预览受管源码的初始 FRAS 草稿\n"
            "  python scripts/aoci_cognition.py verify              # 校验 AOCI 认知资产结构规范\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter
    )

    subparsers = parser.add_subparsers(dest="subcmd", help="子命令")

    p_probe = subparsers.add_parser("probe", help="度量项目规模并评估 AOCI 认知建立需求")
    p_probe.add_argument("--root", help="目标项目根目录（缺省当前工作目录）")
    p_probe.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    p_status = subparsers.add_parser("status", help="查看项目 AOCI 认知资产现状")
    p_status.add_argument("--root", help="目标项目根目录")
    p_status.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    p_init = subparsers.add_parser("init", help="初始化 Volume-first AOCI 认知骨架")
    p_init.add_argument("--root", help="目标项目根目录")
    p_init.add_argument("--name", help="项目标识名")
    p_init.add_argument("--locale", default="zh-CN", help="语种标识 (默认 zh-CN)")
    p_init.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    p_draft = subparsers.add_parser("draft", help="生成受管源码的初始 FRAS 候选草稿行")
    p_draft.add_argument("--root", help="目标项目根目录")
    p_draft.add_argument("--output", help="写入文件路径（留空直接输出到 stdout）")
    p_draft.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    p_verify = subparsers.add_parser("verify", help="校验 AOCI 认知资产与 FRAS 规范")
    p_verify.add_argument("--root", help="目标项目根目录")
    p_verify.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    args = parser.parse_args(argv)

    if not args.subcmd:
        parser.print_help()
        return 0

    try:
        return _execute(args)
    except (OSError, RuntimeError, ValueError) as exc:
        issue = "目标文件已存在，请另选草稿路径" if isinstance(exc, FileExistsError) else (
            "项目目录或索引文件不可用，请核对项目路径、权限与卷格式")
        if args.json:
            print(json.dumps({"ok": False, "error": type(exc).__name__, "message": issue}, ensure_ascii=False))
        else:
            print("[ERROR] " + issue, file=sys.stderr)
        return 1


def _execute(args: argparse.Namespace) -> int:
    target_root = inv.resolve_project_root(args.root)

    if args.subcmd == "probe":
        status = read_project_cognition_status(target_root)
        if args.json:
            print(json.dumps(status, ensure_ascii=False, indent=2))
        else:
            print("=" * 64)
            print(f"🔍 AOCI 项目规模探测报告: {status['project_root']}")
            print("=" * 64)
            m = status["metrics"]
            print(f"- 扫描方式     : {status['scan_authority']}")
            print(f"- 有效源码文件 : {m['source_files']} 个")
            print(f"- 物理代码行数 : {m['code_lines']} 行")
            print(f"- 源码总字节量 : {m['source_bytes']} 字节 ({m['source_bytes'] // 1024} KB)")
            print(f"- 认知建立判定 : [{'NEED' if status['scale_status'] == 'eligible' else 'OPTIONAL'}] {status['scale_status']}")
            for r in status["reasons"]:
                print(f"  · {r}")
            print(f"- 已有AOCI索引 : {'已就绪' if status['initialized'] else '未初始化'}")
            print("=" * 64)
        return 0

    if args.subcmd == "status":
        status = read_project_cognition_status(target_root)
        if args.json:
            print(json.dumps(status, ensure_ascii=False, indent=2))
        else:
            print(f"AOCI 项目状态: {status['project_root']}")
            print(f"  初始化: {'是' if status['initialized'] else '否'}")
            print(f"  已有词条数: {status['code_entries_count']}")
            print(f"  Volumes: {status['volumes']}")
        return 0

    if args.subcmd == "init":
        res = init_aoci_volumes(target_root, args.name, args.locale)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"[OK] AOCI 认知卷初始化完成 ({res['project_root']})")
            if res["created"]:
                print(f"  新建文件: {', '.join(res['created'])}")
            else:
                print("  正式认知资产已存在，无需重复创建。")
        return 0

    if args.subcmd == "draft":
        res = generate_draft_fras(target_root)
        if args.output:
            output = Path(args.output)
            if output.name.lower() in (*_HEADERS, "aoci.database.txt"):
                raise FileExistsError("草稿不能作为正式卷")
            _create(output, res.pop("draft_content"))
            if args.json:
                print(json.dumps({**res, "output": args.output}, ensure_ascii=False, indent=2))
            else:
                print(f"[OK] 已导出 {res['total_files']} 个文件的 FRAS 草稿至: {args.output}")
        elif args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            sys.stdout.write(res["draft_content"])
        return 0

    if args.subcmd == "verify":
        ok, issues = verify_cognition_assets(target_root)
        if args.json:
            print(json.dumps({"ok": ok, "issues": issues, "scope": "local_structure"}, ensure_ascii=False, indent=2))
        else:
            if ok:
                print("[OK] AOCI 认知资产校验通过，格式符合规范！")
            else:
                print(f"[FAIL] 发现 {len(issues)} 处认知一致性问题:")
                for iss in issues:
                    print(f"  - {iss}")
        return 0 if ok else 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
