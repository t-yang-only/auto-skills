#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
_test_aoci_cognition.py — AOCI-CODE 项目认知索引、规模判定与治理生命周期单元测试
=============================================================================
覆盖：
1. 项目根解析与安全源码文件判定（硬安全排除、敏感凭据过滤、有效后缀白名单）；
2. 物理代码行流式统计与度量聚合；
3. 规模阈值评估三值判定 (eligible / below_threshold / unknown) 及边界值；
4. Volume-first 纯文本认知资产初始化 (aoci.txt, aoci.meta.txt, aoci.code.txt)；
5. FRAS 草稿行生成与格式验证；
6. 认知资产结构校验 (verify) 与异常拦截；
7. auto_router aoci 子命令集成与感知待办输出；
8. 变异检查（破坏性测试确保判据不恒绿）。
"""

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

SELF_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SELF_DIR.parent
sys.path.insert(0, str(SELF_DIR))

import aoci_inventory as inv
import aoci_cognition as cog

PASS, FAIL = [], []


def check(name: str, ok: bool, detail: str = ""):
    (PASS if ok else FAIL).append(name)
    print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name,
                           ("  —— " + str(detail)[:150]) if (detail and not ok) else ""))


def _extended_tests():
    print("\n=== 5. 索引边界与全量校验 ===")
    for name in ("../outside.py", "/absolute.py", "C:/outside.py", "x/.Evolution/note.py",
                 "x/SECRETS/session.yaml", "project/credentials.json", ".env.local.yml",
                 ".aoci-runtime/drafts/temp.py", "agent_word/review.py", "a\nb.py", "aoci.code.txt"):
        check(f"排除 {name!r}", not inv.is_safe_source_file(name, {".txt"}))
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        project = base / "带 空格"
        project.mkdir()
        main = project / " main.py"
        main.write_text("x = 1\n\n", encoding="utf8")
        (project / "nested").mkdir()
        (project / "nested/.git").mkdir()
        (project / "nested/ignored.py").write_text("n = 0\n", encoding="utf8")
        (project / "omit").mkdir()
        (project / "omit/ignored.py").write_text("x = 1\n", encoding="utf8")
        (project / "file.py").write_bytes(b"abc\x00abc\n")
        shared = base / "shared.py"
        shared.write_text("print(1)\n", encoding="utf8")
        try:
            os.link(shared, project / "linked.py")
        except OSError:
            pass
        try:
            (project / "alias.py").symlink_to(shared)
        except OSError:
            pass
        files, origin = inv.scan_source_files(project, extra_excludes=["omit"])
        check("非 Git 遍历不跟入嵌套仓、排除目录及链接", origin == "walk" and set(files) <= {main, project / "file.py"} and main in files, files)
        metrics = inv.calculate_metrics(files, project)
        check("二进制伪装源码不贡献规模", metrics["source_files"] == 1 and metrics["code_lines"] == 1, metrics)
        (project / ".git").write_text("gitdir: ../missing\n", encoding="utf8")
        with mock.patch.object(inv.subprocess, "run", side_effect=FileNotFoundError):
            files, origin = inv.scan_source_files(project)
        check("Git 不可用时保留 unknown 避免扫入忽略文件", not files and origin == "unavailable", (files, origin))
        (project / ".git").unlink()
        if shutil.which("git"):
            repo = base / "repo"
            repo.mkdir()
            env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
            def git(*args):
                subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)
            git("init", "-q", "--separate-git-dir", str(base / "external-git"))
            (repo / "src").mkdir()
            (repo / "src/tracked.py").write_text("x=1\n", encoding="utf8")
            git("add", "--", "src/tracked.py")
            (repo / ".gitignore").write_text("src/tracked.py\nsrc/ignored.py\n", encoding="utf8")
            (repo / "src/ignored.py").write_text("x=2\n", encoding="utf8")
            extra = repo / "src/ demo.py"
            extra.write_text("x=3\n", encoding="utf8")
            with mock.patch.dict(os.environ, env, clear=True):
                for root in (repo, repo / "src"):
                    files, origin = inv.scan_source_files(root)
                    check("Git 文件入口与子目录均尊重忽略范围 " + root.name,
                          origin == "git" and set(files) == {extra, repo / "src/tracked.py"}, (files, origin))
        samples = base / "自动提示"
        samples.mkdir()
        for i in range(90):
            (samples / f"file-{i:03}.py").write_text("v = 1\n\npass\n", encoding="utf8")
        (samples / "binary.py").write_bytes(b"value\x00")
        (samples / "private.py").write_text("do_not_scan\n" * 500, encoding="utf8")
        (samples / "omit.py").write_text("ignore\n" * 500, encoding="utf8")
        cfg = {"scope": {"extra_excludes": ["omit.py"]}}
        with mock.patch.object(cog, "_get_cognition_config", return_value=cfg):
            for thresholds, expected in (
                    ({"source_files": 7}, 7), ({"code_lines": 11}, 6),
                    ({"source_bytes": 1, "min_files_for_bytes": 4}, 4)):
                cfg["thresholds"] = thresholds
                with mock.patch.object(inv, "_measure", wraps=inv._measure) as measure:
                    hint = cog.check_project_cognition_need(samples, quick=True)
                check("达到阈值停止读取源码 " + str(thresholds), bool(
                    hint and hint.get("lower_bound") and hint["metrics"]["source_files"] == expected
                    and hint["metrics"]["code_lines"] == expected * 2
                    and expected <= measure.call_count <= expected + 1), (hint, measure.call_count))
                full = cog.check_project_cognition_need(samples)
                check("完整查询与提示使用相同选择规则 " + str(thresholds), bool(
                    full and not full.get("lower_bound") and full["metrics"]["source_files"] == 90
                    and full["metrics"]["code_lines"] == 180 and full["metrics"]["skipped_files"] == 1))
            cfg["thresholds"] = {"source_files": 1000}
            check("低于阈值时不建议建档", cog.check_project_cognition_need(samples, quick=True) is None)
            cfg["thresholds"] = {"source_files": 0}
            check("无效阈值不给出肯定提示", cog.check_project_cognition_need(samples, quick=True) is None)
            cfg["thresholds"] = {"source_files": 3}
            listing = b"file-000.py\x00file-000.py\x00binary.py\x00omit.py\x00private.py\x00"
            response = subprocess.CompletedProcess([], 0, listing)
            with mock.patch.object(inv, "_git_root", return_value=samples), \
                    mock.patch.object(inv.subprocess, "run", return_value=response):
                check("合并中的重复 Git 路径不重复计数", cog.check_project_cognition_need(
                    samples, quick=True) is None)
                response.returncode = 1
                with mock.patch.object(inv.os, "walk") as walk:
                    check("Git 清单失败不退回目录扫描", cog.check_project_cognition_need(
                        samples, quick=True) is None and not walk.called)
        cog.init_aoci_volumes(project)
        code = project / "aoci.code.txt"
        meta = project / "aoci.meta.txt"
        text = code.read_text(encoding="utf8")
        manifest = (project / "aoci.txt").read_bytes()
        check("重复初始化不改动已有文件", not cog.init_aoci_volumes(project)["created"]
              and (project / "aoci.txt").read_bytes() == manifest)
        rows = [f"m{i}.py[CG5S]: F:导出测试 | R:- | A:- | S:-\n" for i in range(80)]
        code.write_text(text + "".join(rows), encoding="utf8")
        check("80 条结构正确的记录通过", cog.verify_cognition_assets(project)[0])
        code.write_text(text + "".join(rows) + "not-for-diagnostics\n", encoding="utf8")
        ok, errors = cog.verify_cognition_assets(project)
        check("抽样范围外损坏也拦截并报告行号，不回显正文",
              not ok and "83" in str(errors) and "not-for-diagnostics" not in str(errors), errors)
        for corrupted in (rows[0].split(" | ")[0], rows[0] * 2, "#AOCI-CODE-VOLUME: 0"):
            code.write_text(text + corrupted, encoding="utf8")
            check("拒绝缺字段、重复对象或冲突卷头", not cog.verify_cognition_assets(project)[0])
        code.write_text(text, encoding="utf8")
        meta_text = meta.read_bytes()
        meta.write_bytes(b"broken")
        check("错误 Meta 标记不应通过", not cog.verify_cognition_assets(project)[0])
        meta.unlink()
        check("缺失元数据不应当作已初始化", not cog.is_aoci_initialized(project))
        meta.write_bytes(meta_text)
        with mock.patch.object(inv, "scan_source_files", side_effect=AssertionError("unexpected scan")):
            result = cog.check_project_cognition_need(project)
        check("已有索引时自动路由不再遍历项目源码", bool(result and result["has_cognition"]))
        def cli(*args):
            p = subprocess.run([sys.executable, "-B", str(SELF_DIR / "aoci_cognition.py"), *args, "--json"],
                               cwd=project, capture_output=True, encoding="utf8", errors="replace", timeout=30)
            try:
                obj = json.loads(p.stdout)
            except ValueError:
                obj = None
            return p.returncode, obj, p.stderr
        rc, obj, err = cli("probe", "--root", "does-not-exist")
        check("目录失效给出结构化失败", rc != 0 and isinstance(obj, dict) and obj.get("ok") is False and "Traceback" not in err, err)
        rc, obj, err = cli("draft", "--root", str(project), "--output", str(code))
        check("草稿不能覆盖正式卷", rc != 0 and code.read_text(encoding="utf8") == text and "Traceback" not in err, err)
        out = base / "candidate.txt"
        rc, obj, err = cli("draft", "--root", str(project), "--output", str(out))
        check("草稿输出与 JSON 模式可组合", rc == 0 and isinstance(obj, dict) and out.is_file()
              and "draft_content" not in obj, err)
        out.write_text("保留已编辑的文本", encoding="utf8")
        rc, obj, err = cli("draft", "--root", str(project), "--output", str(out))
        check("不覆盖已编辑的草稿", rc != 0 and out.read_text(encoding="utf8") == "保留已编辑的文本")
        other = base / "second"
        other.mkdir()
        rc, obj, err = cli("init", "--root", str(other), "--name", "demo\n#Volume: fake")
        check("初始化字段禁止换行", rc != 0 and not list(other.iterdir()))
        other = base / "third"
        other.mkdir()
        (other / "aoci.meta.txt").mkdir()
        rc, obj, err = cli("init", "--root", str(other))
        check("发现非普通卷文件时先停止，不留下半套文件", rc != 0 and len(list(other.iterdir())) == 1
              and "Traceback" not in err)

def _project_index():
    """随项目的脚本索引须覆盖分发实际入口，不能回退到空模板。"""
    ok, errors = cog.verify_cognition_assets(SKILL_ROOT)
    check("随仓代码索引结构完整", ok, errors)
    path = SKILL_ROOT / "aoci.code.txt"
    if not ok or not path.is_file():
        return
    entries = {}
    section = ""
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if line.startswith("==="):
            section = line[3:-3]
        elif section == "scripts" and line.strip() and not line.startswith("#"):
            entries[line.split("[", 1)[0]] = line
    sources = {p.name for p in SELF_DIR.glob("*.py") if p.is_file()}
    check("索引覆盖当前全部脚本且没有已删除脚本", set(entries) == sources,
          sorted(set(entries).symmetric_difference(sources)))
    check("项目脚本索引有具体职责和实际入口", bool(entries) and all(
        "核心逻辑 | R:-" not in row and "待核实职责" not in row and " | A:-" not in row
        for row in entries.values()))
    missing = []
    for name in sorted(sources & set(entries)):
        api = entries[name].partition(" | A:")[2].partition(" | S:")[0]
        if not re.fullmatch(r"[A-Za-z_]\w*(?:,\s*[A-Za-z_]\w*)*", api):
            continue
        module = ast.parse((SELF_DIR / name).read_text(encoding="utf-8-sig"))
        exported = {node.name for node in module.body if isinstance(
            node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))}
        for element in module.body:
            if isinstance(element, ast.Assign):
                exported.update(node.id for node in element.targets if isinstance(node, ast.Name))
        missing += [(name, key) for key in map(str.strip, api.split(",")) if key not in exported]
    check("索引列出的模块级 Python 接口仍然存在", not missing, missing)


def main():
    print("=== 1. 源码安全性与白名单过滤测试 ===")
    check("安全源码匹配: .py 文件", inv.is_safe_source_file("src/main.py"))
    check("安全源码匹配: .ts 文件", inv.is_safe_source_file("frontend/app.tsx"))
    check("安全源码匹配: Dockerfile", inv.is_safe_source_file("deploy/Dockerfile"))
    check("硬排除匹配: node_modules 目录", not inv.is_safe_source_file("node_modules/pkg/index.js"))
    check("硬排除匹配: .git 目录", not inv.is_safe_source_file(".git/config"))
    check("硬排除匹配: .evolution 目录", not inv.is_safe_source_file(".evolution/secrets/token.txt"))
    check("硬排除匹配: venv 目录", not inv.is_safe_source_file(".venv/lib/python3.12/site.py"))
    check("凭据过滤: db.password", not inv.is_safe_source_file("config/db.password"))
    check("凭据过滤: secrets/db.password", not inv.is_safe_source_file("secrets/db.password"))
    check("凭据过滤: id_rsa 密钥", not inv.is_safe_source_file("keys/id_rsa"))

    print("\n=== 2. 规模度量与三值阈值评估测试 ===")
    # 模拟小型轻量项目 (below_threshold)
    m_small = {"source_files": 10, "code_lines": 800, "source_bytes": 50000}
    st_small, r_small = inv.evaluate_thresholds(m_small)
    check("小型项目评定为 below_threshold", st_small == "below_threshold", str(r_small))

    # 模拟文件数达标项目 (eligible)
    m_files = {"source_files": 45, "code_lines": 1500, "source_bytes": 100000}
    st_files, r_files = inv.evaluate_thresholds(m_files)
    check("文件数达标评定为 eligible", st_files == "eligible" and "源码数达到阈值" in r_files[0], str(r_files))

    # 模拟代码行达标项目 (eligible)
    m_lines = {"source_files": 15, "code_lines": 5500, "source_bytes": 200000}
    st_lines, r_lines = inv.evaluate_thresholds(m_lines)
    check("代码行达标评定为 eligible", st_lines == "eligible" and "代码行数达到阈值" in r_lines[0], str(r_lines))

    # 模拟空项目 (unknown)
    m_empty = {"source_files": 0, "code_lines": 0, "source_bytes": 0}
    st_empty, r_empty = inv.evaluate_thresholds(m_empty)
    check("空项目评定为 unknown", st_empty == "unknown", str(r_empty))

    print("\n=== 3. 隔离夹具：Volume-first 资产初始化与 FRAS 生成测试 ===")
    with tempfile.TemporaryDirectory() as tmp:
        proj = Path(tmp) / "demo_proj"
        proj.mkdir()
        src_dir = proj / "src"
        src_dir.mkdir()
        (src_dir / "app.py").write_text("import os\nprint('hello')\n", encoding="utf-8")
        (src_dir / "util.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")

        # 首次初始化
        res = cog.init_aoci_volumes(proj, project_name="demo")
        check("初始化成功", res["status"] == "ready")
        check("生成 aoci.txt (Root)", (proj / "aoci.txt").is_file())
        check("生成 aoci.meta.txt (Meta)", (proj / "aoci.meta.txt").is_file())
        check("生成 aoci.code.txt (Code)", (proj / "aoci.code.txt").is_file())

        root_txt = (proj / "aoci.txt").read_text(encoding="utf-8")
        check("aoci.txt 包含 Root Manifest 标识", "#AOCI-ROOT-MANIFEST: 1" in root_txt)
        check("aoci.txt 声明 code volume", "id=code" in root_txt)

        meta_txt = (proj / "aoci.meta.txt").read_text(encoding="utf-8")
        check("aoci.meta.txt 包含标签字典", "[Tag dictionary: code]" in meta_txt)

        # 草稿生成
        draft_res = cog.generate_draft_fras(proj)
        check("成功提取受管文件草稿", draft_res["total_files"] == 2)
        check("草稿包含标准 FRAS 行", "app.py[CG5S]: F:" in draft_res["draft_content"])

        # 写入草稿并校验
        (proj / "aoci.code.txt").write_text(draft_res["draft_content"], encoding="utf-8")
        ok_v, issues_v = cog.verify_cognition_assets(proj)
        check("校验通过", ok_v, str(issues_v))

        # 变异测试：破坏 aoci.txt 必须能够被 verify 拦截
        (proj / "aoci.txt").write_text("corrupted content", encoding="utf-8")
        ok_mut, issues_mut = cog.verify_cognition_assets(proj)
        check("变异：损坏 aoci.txt 能被 verify 拦截", not ok_mut, str(issues_mut))

    print("\n=== 4. CLI 命令与子进程调用契约测试 ===")
    sub_env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")

    # aoci_cognition.py --help
    r_help = subprocess.run([sys.executable, str(SELF_DIR / "aoci_cognition.py"), "--help"],
                            cwd=str(SKILL_ROOT), env=sub_env, capture_output=True, text=True, errors="replace")
    check("aoci_cognition.py --help rc=0", r_help.returncode == 0)
    check("aoci_cognition.py --help 包含命令说明", "probe" in r_help.stdout and "status" in r_help.stdout)

    # aoci_cognition.py probe --json
    r_probe = subprocess.run([sys.executable, str(SELF_DIR / "aoci_cognition.py"), "probe", "--json"],
                             cwd=str(SKILL_ROOT), env=sub_env, capture_output=True, text=True, errors="replace")
    check("aoci_cognition.py probe --json rc=0", r_probe.returncode == 0)
    check("probe 输出为标准 JSON 且包含 metrics", '"source_files"' in r_probe.stdout and '"scale_status"' in r_probe.stdout)

    # auto_router.py aoci 子命令转发
    r_router = subprocess.run([sys.executable, str(SELF_DIR / "auto_router.py"), "aoci", "status", "--json"],
                              cwd=str(SKILL_ROOT), env=sub_env, capture_output=True, text=True, errors="replace")
    check("auto_router.py aoci status --json rc=0", r_router.returncode == 0)
    check("auto_router 转发得到完整 status JSON", '"project_root"' in r_router.stdout)

    _extended_tests()
    _project_index()
    print("\n" + "=" * 64)
    total = len(PASS) + len(FAIL)
    print("RESULT: %s (%d/%d)" % ("ALL_PASS" if not FAIL else "HAS_FAIL", len(PASS), total))
    print("=" * 64)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
