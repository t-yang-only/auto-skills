#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wizard_setup 的两个新守卫的单元测试（2026-10-01 缺陷修复配套）。

覆盖：
  1. **purge 必须跳过链接形态的根** —— 否则它会经 junction 把快照的凭据
     硬链接删掉，落库链路全线失效（实测 P1）。
  2. **KNOWN_AGENT_PATHS 必须含 Gemini CLI** —— 漏一个 harness 会让
     --link / --check-deploy / purge 三处守卫同时失效（实测：纳入后立刻
     从 .gemini 清出 6 个实体凭据残留）。
  3. **check_deployment 的「含凭据」检测必须真的会报**，且
     **--check-deploy 见到 leaked 必须 exit 1**（报出来却不拦住＝没有门禁）。
     含正向对照（无凭据不能报）与链接形态豁免（凭据属快照，是设计使然）。

为什么是单元测试而不是改 harness 根的端到端测试：那需要 unlink/deploy 真实
harness 根，副作用大且不可在 CI 跑。这里用「合成根 + monkeypatch
KNOWN_AGENT_PATHS」把判据本身验穿，不触碰任何真实 harness 根。

⚠️ 一条必须记住的教训（本条目的由来）：本文件曾声称第 3 项
「端到端的负向验证已人工做过一次（副本形态放真凭据 → 守卫报 🔴 含凭据）」，
但那次人工验证把探针放在了 `<root>/skills/_guardtest/config/db.password`，
而守卫查的是 `<root>/skills/auto-skills/config/db.password` —— **路径对不上，
守卫根本没被触发**，当时得到的「全部根内容一致、无凭据残留」是无意义的。
文档里写「验证过了」而实际没验到，比不写更危险：后来人会据此跳过这一步。
现在它由自动化判据守着，且带变异检查。
"""
import importlib.util
import io
import json
import os
import pathlib
import stat
from unittest import mock
import subprocess
import sys
import tempfile

from _test_isolation import make_directory_link

SCRIPT = pathlib.Path(__file__).resolve().parent / "wizard_setup.py"
PASS, FAIL, SKIPS = [], [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name,
                           ("  —— " + str(detail)[:150]) if detail else ""))


def skip(tag, reason):
    # 记一项「未执行」：既不算通过、也不许被 ALL_PASS 掩盖（agy 第 38 轮 C1）。
    SKIPS.append((tag, reason))
    print("  [SKIP] %s: %s" % (tag, reason))


def directory_link(path, target):
    """Windows 实测 Junction，其余平台实测目录 symlink。"""
    if not make_directory_link(path, target, require_junction=False):
        raise OSError("无法创建测试目录链接")


# 在另一进程中故意跳过 finally/atexit。普通异常只能验证回滚，不能验证断电式中断。
_PUBLISH_WORKER = r"""
import os
import sys
from pathlib import Path

scripts, root, scratch = map(Path, sys.argv[1:4])
point = sys.argv[4]
sys.path.insert(0, str(scripts))
for key in ("HOME", "USERPROFILE", "AUTO_SKILLS_STATS_DIR", "AUTO_SKILLS_DB_ISOLATE",
            "AUTO_SKILLS_REGISTRY_DIR", "AUTO_SKILLS_JOURNAL_DIR"):
    os.environ[key] = str(scratch)
os.environ["AUTO_SKILLS_SYNC_DISABLE"] = "1"
import config_manager as cfg
cfg.CONFIG_DIR = scratch / "config"
cfg.CONFIG_FILE = cfg.CONFIG_DIR / "config.yaml"
cfg.EVOLUTION_OVERRIDE = scratch / ".evolution" / "config.yaml"
import wizard_setup as wizard
wizard.SKILL_ROOT = root
wizard.KNOWN_AGENT_PATHS = []
move = wizard._move

def injected(src, dst, expected):
    move(src, dst, expected)
    if (point == "old" and src.name == "snapshot") or (point == "new" and dst.name == "snapshot"):
        os._exit(73)

wizard._move = injected
snapshot = wizard.build_dist()
sys.exit(bool(wizard.BUILD_DIST_WARNINGS or not (snapshot / "SKILL.md").is_file()))
"""


def _test_sharing_retry(wiz, snapshot):
    """真实读句柄会阻碍 Windows 重命名。POSIX 允许在读者尚未关闭时更名。"""
    metadata = wiz._metadata(snapshot)
    replace, rename = os.replace, pathlib.Path.rename
    held, retried = set(), set()

    def opened(step, path, operation):
        if step in held:
            retried.add(step)
            return operation()
        held.add(step)
        with path.open("rb") as reader:
            reader.read(1)
            return operation()

    def sharing_replace(source, target):
        if pathlib.Path(target) == metadata:
            step = "commit" if wiz._record(snapshot).get("pending") else "prepare"
            return opened(step, metadata, lambda: replace(source, target))
        return replace(source, target)

    def sharing_rename(source, target):
        if source == snapshot:
            return opened("old", source / "SKILL.md", lambda: rename(source, target))
        return rename(source, target)

    with mock.patch.object(os, "replace", sharing_replace), mock.patch.object(pathlib.Path, "rename", sharing_rename):
        wiz.build_dist()
    check("短暂只读占用不能中断发布，Windows 共享冲突可重试",
          held == {"prepare", "commit", "old"} and (os.name != "nt" or bool(retried))
          and not wiz.BUILD_DIST_WARNINGS and not wiz._record(snapshot).get("pending"),
          wiz.BUILD_DIST_WARNINGS)


def _test_record_identity(wiz, snapshot):
    """旧 Python 上的 32 位卷 ID 可恢复，父目录或卷编号不符必须拒绝。"""
    metadata = wiz._metadata(snapshot)
    original = metadata.read_bytes()
    expected = wiz._record(snapshot)
    actual = expected["parent"]

    def entries(data):
        return data["parent"], data["id"], data["pending"]["old"], data["pending"]["new"]

    def refuses(data):
        metadata.write_text(json.dumps(data), encoding="utf-8")
        try:
            wiz._record(snapshot)
        except RuntimeError:
            return True
        return False

    translated = False
    try:
        other = json.loads(original)
        other["parent"][1] += 1
        check("恢复记录拷到另一父目录时拒绝接管", refuses(other))
        native = wiz._windows_file_id(snapshot.parent) if os.name == "nt" else actual
        foreign = json.loads(original)
        for entry in entries(foreign):
            entry[0] = (native[0] ^ (1 << 44)) | (1 << 40)
        check("同低位不同完整卷序列号不允许恢复", refuses(foreign))
        if os.name != "nt" or native[0] <= 0xFFFFFFFF or native[1] != actual[1]:
            return
        low = native[0] & 0xFFFFFFFF
        alternate = low if native == actual else native[0]
        other = json.loads(original)
        for entry in entries(other):
            entry[0] = alternate
        other["pending"]["new"][0] = actual[0]
        check("拒绝同一恢复记录内混入两种卷编号", refuses(other))
        other["pending"]["new"][0] = alternate
        stored = json.dumps(other).encode("utf-8")
        metadata.write_bytes(stored)
        check("跨 Python 核实原生卷和文件 ID，读取兼容记录不改盘",
              wiz._record(snapshot) == expected and metadata.read_bytes() == stored)
        translated = True
    finally:
        # 正例将跨版本记录留给后续真实恢复，其他平台还原原始字节。
        if not translated:
            metadata.write_bytes(original)


def test_publish_recovery(wiz, home):
    src = home / "skills & 100% 中文"
    (src / ".evolution").mkdir(parents=True)
    marker = src / ".evolution" / "must-survive"
    marker.write_text("vault", encoding="utf-8")
    doc = src / "SKILL.md"
    doc.write_text("old", encoding="utf-8")
    host = home / "host"
    host.mkdir()
    entry = host / "auto-skills"

    def worker(point):
        scratch = pathlib.Path(tempfile.mkdtemp(dir=home))
        return subprocess.Popen(
            [sys.executable, "-B", "-X", "utf8", "-c", _PUBLISH_WORKER,
             str(SCRIPT.parent), str(src), str(scratch), point], cwd=scratch,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace")

    def finish(process):
        try:
            output = process.communicate(timeout=60)[0]
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
        return process.returncode, output

    with mock.patch.object(wiz, "SKILL_ROOT", src), mock.patch.object(wiz, "KNOWN_AGENT_PATHS", [("A", host)]):
        snapshot = wiz.build_dist()
        directory_link(entry, snapshot)
        _test_sharing_retry(wiz, snapshot)
        if os.name == "nt":
            old = wiz._identity(snapshot)
            with (snapshot / "SKILL.md").open("rb") as busy:
                busy.read(1)
                wiz.build_dist()
            check("持续占用时提示关闭程序、保留旧快照并撤回切换标记",
                  any("写入权限" in err for err in wiz.BUILD_DIST_WARNINGS)
                  and wiz._identity(snapshot) == old and not wiz._record(snapshot).get("pending"))
            wiz.build_dist()
            check("文件占用释放后再次发布成功",
                  not wiz.BUILD_DIST_WARNINGS and wiz._identity(snapshot) != old)
        check("从快照启动能识别原始真源", wiz._installer_root(snapshot) == src)
        doc.write_text("new", encoding="utf-8")
        before = wiz._identity(snapshot)
        real_verify = wiz._verify_payload

        def post_failure(path, *args, **kwargs):
            if path == snapshot:
                raise OSError("post-publish probe")
            return real_verify(path, *args, **kwargs)

        with mock.patch.object(wiz, "_verify_payload", side_effect=post_failure):
            wiz.build_dist()
        check("发布后复核异常自动回滚到原目录", before == wiz._identity(snapshot)
              and any("OSError" in warning for warning in wiz.BUILD_DIST_WARNINGS)
              and all("post-publish probe" not in warning for warning in wiz.BUILD_DIST_WARNINGS))
        for point in ("old", "new"):
            rc, output = finish(worker(point))
            check(f"在移动 {point} 后强制终止子进程", rc == 73, output[-100:])
            check("强制中断后留下准确恢复记录", "pending" in wiz._record(snapshot))
            if point == "old":
                check("快照暂缺时精确辨认链接，不混淆同名异目录或同目录异名",
                      wiz._points_to(entry, snapshot) and not wiz._points_to(entry, host / snapshot.name)
                      and not wiz._points_to(entry, snapshot.with_name("unrelated")))
                _test_record_identity(wiz, snapshot)
            check("只读巡检报告待恢复且不改变现场",
                  wiz.check_deployment(False)[0].get("pending") and "pending" in wiz._record(snapshot))
            prior = _entry_manifest(wiz, home)
            with mock.patch.object(wiz, "CONNECT_FAILURES", []), \
                    mock.patch.object(wiz, "_preflight_setup", return_value={}), \
                    mock.patch.object(wiz.config_manager, "update_value") as save, \
                    mock.patch.object(sys, "stdout", io.StringIO()), \
                    mock.patch.object(sys, "stderr", io.StringIO()) as err, \
                    mock.patch.object(sys, "argv", ["wizard_setup.py", "--connect-agents", "--dry-run"]):
                preview = wiz.main()
                connected = wiz.connect_agents(["A"])
                failures = list(wiz.CONNECT_FAILURES)
                auto = wiz.run_auto_setup()
            check(f"在 {point} 切换中断后连接、预演与引导保留原链接，提示先恢复共享快照",
                  preview == 1 and not connected and failures == ["A"] and not auto
                  and not save.called and "--deploy" in err.getvalue()
                  and prior == _entry_manifest(wiz, home))
            with mock.patch.object(wiz, "_prepare_snapshot", side_effect=OSError("offline")):
                wiz.build_dist()
            check("再次构建前已恢复原快照，即使新构建仍不可用",
                  before == wiz._identity(snapshot)
                  and (entry / "SKILL.md").read_text(encoding="utf-8") == "old"
                  and not wiz._record(snapshot).get("pending"))
        jobs = [worker("concurrent") for _ in range(3)]
        results = [finish(job) for job in jobs]
        check("三进程同时重建均成功", all(rc == 0 for rc, _ in results), results)
        check("并发重建后内容、私有区与发布记录一致",
              (entry / "SKILL.md").read_text(encoding="utf-8") == "new"
              and marker.read_text(encoding="utf-8") == "vault"
              and wiz.check_deployment(False)[0]["status"] == "linked"
              and wiz._record(snapshot)["id"] == wiz._identity(snapshot))
        check("并发重建没有遗留临时目录",
              not [p.name for p in snapshot.parent.iterdir() if p.is_dir() and p != snapshot])


        doc.write_text("third", encoding="utf-8")
        previous_id = wiz._identity(snapshot)
        rc, _ = finish(worker("new"))
        (snapshot / "after-crash.txt").write_text("extra", encoding="utf-8")
        wiz._recover_deployment("auto")
        preserved = [p / "after-crash.txt" for p in snapshot.parent.glob(".snapshot.stage-*")
                     if (p / "after-crash.txt").is_file()]
        check("中断后新目录上的额外资料随候选保留",
              rc == 73 and wiz._identity(snapshot) == previous_id and len(preserved) == 1
              and preserved[0].read_text(encoding="utf-8") == "extra")
        rc, _ = finish(worker("old"))
        stage, _ = wiz._slots(snapshot, wiz._record(snapshot)["pending"]["token"])
        moved = home / "test-stage"
        assert stage.resolve().is_relative_to(home.resolve()) and moved.parent.resolve() == home.resolve()
        stage.rename(moved)
        stage.mkdir()
        (stage / "unrelated").write_text("user", encoding="utf-8")
        wiz._recover_deployment("auto")
        check("中断后候选被替换仍可归位已确认的旧快照，未知对象原样保留",
              rc == 73 and wiz._identity(snapshot) == previous_id and marker.is_file()
              and (stage / "unrelated").read_text(encoding="utf-8") == "user")


def test_legacy_upgrade(wiz, home):
    """旧包没有发布记录。回滚必须完整恢复，升级成功后必须保留额外资料。"""
    src = home / "src"
    snapshot = src / ".dist" / "snapshot"
    host = home / "agent"
    host.mkdir()
    target = host / "auto-skills"
    vault = src / ".evolution"
    vault.mkdir(parents=True)
    marker = vault / "private.txt"
    marker.write_text("survive", encoding="utf-8")
    doc = "---\nname: auto-skills\n---\n"
    (src / "SKILL.md").write_text(doc + "new", encoding="utf-8")
    (snapshot / "scripts").mkdir(parents=True)
    (snapshot / "SKILL.md").write_text(doc + "old", encoding="utf-8")
    extra = snapshot / "notes.md"
    extra.write_text("personal", encoding="utf-8")
    (snapshot / "scripts" / "old.py.mutpyc").write_bytes(b"old-cache")
    directory_link(snapshot / ".evolution", vault)
    directory_link(target, snapshot)
    move = wiz._move
    prior_id = wiz._identity(snapshot)

    def fail_second_move(source, destination, expected):
        if destination == snapshot and ".stage-" in source.name:
            raise PermissionError("swap blocked")
        move(source, destination, expected)

    with mock.patch.object(wiz, "SKILL_ROOT", src), \
            mock.patch.object(wiz, "KNOWN_AGENT_PATHS", [("A", host)]):
        with mock.patch.object(wiz, "_move", side_effect=fail_second_move):
            wiz.build_dist()
        check("旧版切换失败时宿主仍读到原目录和额外资料",
              any("PermissionError" in msg for msg in wiz.BUILD_DIST_WARNINGS)
              and all("swap blocked" not in msg for msg in wiz.BUILD_DIST_WARNINGS)
              and wiz._identity(snapshot) == prior_id and target.samefile(snapshot)
              and (target / "notes.md").read_text(encoding="utf-8") == "personal"
              and (target / "scripts/old.py.mutpyc").read_bytes() == b"old-cache")
        wiz.build_dist()
        backups = list(snapshot.parent.glob(".snapshot.previous-*"))
        check("未受管旧版按原样保留，缓存与用户资料不混入新快照",
              not wiz.BUILD_DIST_WARNINGS and len(backups) == 1
              and wiz._identity(backups[0]) == prior_id and not extra.exists()
              and not (target / "scripts/old.py.mutpyc").exists()
              and (backups[0] / "notes.md").read_text(encoding="utf-8") == "personal"
              and (backups[0] / "scripts/old.py.mutpyc").read_bytes() == b"old-cache")
        cache_note = snapshot / "__pycache__" / "saved.md"
        cache_note.parent.mkdir()
        cache_note.write_text("saved", encoding="utf-8")
        wiz.build_dist()
        check("缓存目录里的额外资料不能被当作字节码回收",
              any((p / "__pycache__/saved.md").exists() for p in snapshot.parent.glob(".snapshot.previous-*"))
              and (snapshot / ".evolution").samefile(vault)
              and marker.read_text(encoding="utf-8") == "survive")


def test_template_upgrade(wiz, home):
    """客户端会把任意 SKILL.md 注册成技能，只有源端根模板需要兼容旧文件名。"""
    src = home / "source"
    links, copies = home / "links", home / "copies"
    links.mkdir()
    copies.mkdir()
    entry, copy = links / "auto-skills", copies / "auto-skills"
    old, new = "template/SKILL.md", "template/SKILL.template.md"
    docs = {"SKILL.md", "tools/real/SKILL.md", "tools/real/template/SKILL.md",
            "tools/real/template/SKILL.template.md"}
    for rel in docs | {old}:
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(rel, encoding="utf-8")
    original = (src / old).read_bytes()
    old_id = wiz._identity(src / old)
    with mock.patch.object(wiz, "SKILL_ROOT", src), \
            mock.patch.object(wiz, "KNOWN_AGENT_PATHS", [("link", links), ("copy", copies)]):
        def publish():
            out = io.StringIO()
            with mock.patch.object(sys, "stdout", out):
                snapshot = wiz.build_dist()
                with wiz._destination(copy) as data:
                    wiz._publish_copy(copy, data)
            return snapshot, out.getvalue()

        snapshot, notice = publish()
        directory_link(entry, snapshot)
        check("旧模板单独存在时照旧分发并提示缺少新模板",
              new in notice and not wiz.BUILD_DIST_WARNINGS
              and all(set(wiz._file_map(p)) == docs | {old} for p in (src, entry, copy)))
        (src / new).write_bytes(original)
        check("源端双模板仅从分发清单排除旧名，旧快照与副本均报陈旧",
              set(wiz._file_map(src)) == docs | {new}
              and set(wiz._file_map(src, source=False)) == docs | {old, new}
              and all(r["status"] == "stale" and r["missing"] == [new] and r["extra"] == [old]
                      for r in wiz.check_deployment(False)))
        snapshot, notice = publish()
        check("旧版升级后只发布新版模板，真实技能及嵌套模板均保留",
              not wiz.BUILD_DIST_WARNINGS and new not in notice
              and all(set(wiz._file_map(p)) == docs | {new} and not (p / old).exists()
                      for p in (entry, copy))
              and [r["status"] for r in wiz.check_deployment(False)] == ["linked", "ok"])
        (src / new).write_bytes(b"updated template")
        for p in (snapshot, copy):
            (p / old).write_bytes(b"user note")
        check("客户端重新出现旧文件时按物理内容报告差异",
              all(r["status"] == "stale" and r["extra"] == [old] and r["changed"] == [new]
                  for r in wiz.check_deployment(False)))
        out = io.StringIO()
        with mock.patch.object(sys, "stdout", out), \
                mock.patch.object(sys, "argv", ["wizard_setup.py", "--deploy"]), \
                mock.patch.object(wiz.config_manager, "update_value", return_value=True):
            try:
                code = wiz.main()
            except SystemExit as exc:
                code = exc.code
        notice = out.getvalue()
        check("新旧内容不同提示保留原文件，源端不改动且只分发新版",
              code == 0 and notice.count("模板内容不同") == 1
              and old in notice and new in notice and "保留" in notice
              and wiz._identity(src / old) == old_id and (src / old).read_bytes() == original
              and all(not (p / old).exists() and (p / new).read_bytes() == b"updated template"
                      for p in (snapshot, copy)))
        check("客户自行加回的旧模板随旧目录保留备份",
              all(any((p / old).read_bytes() == b"user note"
                      for p in active.parent.glob(f".{active.name}.previous-*") if (p / old).is_file())
                  for active in (snapshot, copy)))
        (src / old).unlink()
        snapshot, notice = publish()
        check("公开新版仅有新模板时干净分发",
              not wiz.BUILD_DIST_WARNINGS and old not in notice and new not in notice
              and all(set(wiz._file_map(p)) == docs | {new} for p in (src, entry, copy)))
        (src / old).write_bytes(original)
        (src / new).unlink()
        outside = home / "outside"
        outside.mkdir()
        (outside / "keep").write_bytes(b"untouched")
        directory_link(src / new, outside)
        snapshot, notice = publish()
        check("同名目录链接不能触发模板替换或展开外部内容",
              not wiz.BUILD_DIST_WARNINGS and new in notice
              and all(set(wiz._file_map(p)) == docs | {old} and not (p / new).exists()
                      for p in (snapshot, copy))
              and (outside / "keep").read_bytes() == b"untouched")


def test_unrelated_entry(wiz, home):
    src, host, other = (home / d for d in ("src", "host", "documents"))
    for directory in (src, host, other):
        directory.mkdir()
    (src / "SKILL.md").write_text("---\nname: auto-skills\n---\n", encoding="utf-8")
    (other / "notes.md").write_text("user", encoding="utf-8")
    target = host / "auto-skills"
    directory_link(target, other)
    with mock.patch.object(wiz, "SKILL_ROOT", src), mock.patch.object(wiz, "KNOWN_AGENT_PATHS", [("A", host)]):
        before = wiz._identity(target)
        with mock.patch.object(sys, "argv", ["wizard_setup.py", "--deploy"]):
            try:
                code = wiz.main()
            except SystemExit as exc:
                code = exc.code
        check("自动修复不移动陌生目录链接，也不新建快照", code == 1
              and wiz._identity(target) == before and target.samefile(other) and not (src / ".dist").exists())
        result = wiz.unlink_agents(["A"])
        check("退出共享模式不移除陌生链接", result["errors"] and wiz._identity(target) == before)
        result = wiz.link_agents(["A"], mode="link")
        backups = list(host.glob(".auto-skills.previous-*"))
        check("显式重链时保留原来的陌生链接及目标资料", result["linked"] == ["A"]
              and len(backups) == 1 and wiz._identity(backups[0]) == before
              and backups[0].samefile(other) and (other / "notes.md").read_text(encoding="utf-8") == "user")

    foreign = home / "another-source"
    snapshot = foreign / ".dist" / "snapshot"
    snapshot.mkdir(parents=True)
    (foreign / "SKILL.md").write_text("---\nname: auto-skills\n---\n", encoding="utf-8")
    (snapshot / "SKILL.md").write_text("---\nname: unrelated\n---\n", encoding="utf-8")
    before = wiz._identity(snapshot)
    unknown_host = home / "foreign-host"
    unknown_host.mkdir()
    directory_link(unknown_host / "auto-skills", snapshot)
    with mock.patch.object(wiz, "SKILL_ROOT", foreign), \
            mock.patch.object(wiz, "KNOWN_AGENT_PATHS", [("A", unknown_host)]):
        with mock.patch.object(sys, "argv", ["wizard_setup.py", "--deploy", "--dry-run"]):
            preview_code = wiz.main()
        check("快照位置已有其他技能时预演必须报告冲突", preview_code == 1)
        wiz.build_dist()
        check("快照位置已有其他技能时保留原目录且不添加锁文件",
              bool(wiz.BUILD_DIST_WARNINGS) and wiz._identity(snapshot) == before
              and not (foreign / ".evolution").exists()
              and list(snapshot.parent.iterdir()) == [snapshot])


def test_reused_target(wiz, home):
    """宿主目录 ID 未变时仍应识别其他技能，记录和锁被占用时不得覆盖。"""
    source, host, empty = (home / name for name in ("source", "host", "empty"))
    for folder in (source, host, empty / "auto-skills"):
        folder.mkdir(parents=True)
    doc = "---\nname: auto-skills\n---\n"
    other = "---\nname: other-skill\n---\n"
    (source / "SKILL.md").write_text(doc, encoding="utf-8")
    target = host / "auto-skills"
    with mock.patch.object(wiz, "SKILL_ROOT", source), \
            mock.patch.object(wiz, "KNOWN_AGENT_PATHS", [("A", host), ("E", empty)]), \
            mock.patch.object(wiz.config_manager, "update_value", return_value=True):
        before = wiz._identity(empty / "auto-skills")
        result = wiz.link_agents(["E"], mode="link")
        check("未知空目录同样保留在原位", result["errors"]
              and wiz._identity(empty / "auto-skills") == before and not (source / ".dist").exists())

        copied = wiz.connect_agents(["A"])
        check("先交付可识别的实物副本", copied == ["A"])
        (target / "SKILL.md").write_text(other, encoding="utf-8")
        untouched = target / "config/db.password"
        untouched.parent.mkdir()
        untouched.write_text("personal", encoding="utf-8")
        state = wiz.check_deployment(False)
        removed = wiz.purge_deployed_secrets(False, ["A"])
        check("旧记录不授权移动已改装的技能或删除其同名文件",
              state[0].get("unmanaged") and not removed and untouched.read_text(encoding="utf-8") == "personal"
              and wiz.link_agents(["A"], mode="link")["errors"] and untouched.exists())
        wiz.PURGE_FAILURES.clear()

        snapshot = wiz.build_dist()
        metadata = wiz._metadata(snapshot)
        old_meta = metadata.read_bytes()
        with mock.patch.object(wiz.os, "fsync", side_effect=OSError("no flush")):
            wiz.build_dist()
        check("写入恢复记录未能刷盘时不发布且无残留临时文件",
              bool(wiz.BUILD_DIST_WARNINGS) and metadata.read_bytes() == old_meta
              and not list(snapshot.parent.glob("*.tmp")) and not list(snapshot.parent.glob(".snapshot.stage-*")))

        (snapshot / "SKILL.md").write_text(other, encoding="utf-8")
        original = wiz._identity(snapshot)
        wiz.build_dist()
        check("旧记录也不授权替换已改装的共享快照",
              bool(wiz.BUILD_DIST_WARNINGS) and wiz._identity(snapshot) == original
              and (snapshot / "SKILL.md").read_text(encoding="utf-8") == other)
        (snapshot / "SKILL.md").write_text(doc, encoding="utf-8")
        verify = wiz._verify_payload

        def changed_record(path, *args, **kwargs):
            checksum = verify(path, *args, **kwargs)
            if path == snapshot:
                metadata.write_bytes(b"user-owned")
            return checksum

        with mock.patch.object(wiz, "_verify_payload", changed_record):
            wiz.build_dist()
        check("发布期间被换掉的记录保留，旧目录恢复原位",
              bool(wiz.BUILD_DIST_WARNINGS) and metadata.read_bytes() == b"user-owned"
              and wiz._identity(snapshot) == original)


def test_snapshot(wiz, home):
    src = home / "source"
    (src / ".evolution" / "knowledge").mkdir(parents=True)
    vault = src / ".evolution" / "knowledge" / "private.txt"
    vault.write_text("test-vault", encoding="utf-8")
    (src / "config").mkdir()
    old_password = src / "config" / "db.password"
    old_password.write_text("test-only", encoding="utf-8")
    doc = src / "SKILL.md"
    doc.write_text("v1", encoding="utf-8")
    runtime = (".dist/skip", "agent_word/skip", ".cache/index", ".env", "a.py.mutpyc",
               "script.py.bak-123", ".events.autoskills.guard", "file.tmp",
               "tools/.onboard-review.tmp/in-progress.md", "tools/.registry.json.123.tmp",
               "tools/.registry.json.autoskills.guard",
               "sub/.pytest_cache/state", "sub/node_modules/item", ".venv/skip")
    for rel in runtime:
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text("private", encoding="utf-8")
    (src / "tools/registry.json").write_text("{}", encoding="utf-8")
    host = home / ".zcode" / "skills"
    host.mkdir(parents=True)
    entry = host / "auto-skills"

    with mock.patch.object(wiz, "SKILL_ROOT", src), \
            mock.patch.object(wiz, "KNOWN_AGENT_PATHS", [("A", host)]):
        snapshot = wiz.build_dist()
        check("快照构建不留运行期文件", not [n for n in runtime if (snapshot / n).exists()])
        check("源与快照清单均只含有效负载", set(wiz._file_map(src)) ==
              set(wiz._file_map(snapshot)) == {"SKILL.md", "tools/registry.json"})
        check("纳管中的临时目录不分发，正式台账正常交付",
              not (snapshot / "tools/.onboard-review.tmp").exists()
              and (snapshot / "tools/registry.json").read_text(encoding="utf-8") == "{}")
        check("旧布局凭据必须为硬链接",
              (snapshot / "config" / "db.password").samefile(old_password))
        check("快照的私有区链接精确指回源", (snapshot / ".evolution").samefile(src / ".evolution"))
        directory_link(entry, snapshot)
        check("从链接访问正常快照", wiz.check_deployment(False)[0]["status"] == "linked")
        guard = snapshot.with_name(".snapshot.autoskills.guard")
        guard.write_bytes(b"foreign")
        with mock.patch.object(sys, "argv", ["wizard_setup.py", "--deploy", "--dry-run"]):
            preview_code = wiz.main()
        check("预演拒绝被占用的部署锁且保留其内容", preview_code == 1 and guard.read_bytes() == b"foreign")
        guard.write_bytes(b"")
        other = home / "foreign"
        other.mkdir()
        link = snapshot / ".evolution"
        if link.is_symlink():
            link.unlink()
        else:
            link.rmdir()
        directory_link(link, other)
        check("错指可读目录的私有区也要报漂移", wiz.check_deployment(False)[0]["status"] == "stale")
        wiz.build_dist()
        doc.write_text("v2", encoding="utf-8")
        with mock.patch.object(wiz.shutil, "copytree", side_effect=OSError("copy probe")):
            try:
                wiz.build_dist()
            except OSError:
                pass
            check("复制失败仍可经旧链接读取 v1", (entry / "SKILL.md").is_file() and
                  (entry / "SKILL.md").read_text(encoding="utf-8") == "v1")
            check("复制失败记入告警", bool(wiz.BUILD_DIST_WARNINGS))
        original = wiz._prepare_snapshot

        def source_changed(stage):
            original(stage)
            doc.write_text("changed", encoding="utf-8")

        def extra_runtime(stage):
            original(stage)
            (stage / "forbidden.tmp").write_text("runtime", encoding="utf-8")

        with mock.patch.object(wiz, "_prepare_snapshot", side_effect=extra_runtime):
            wiz.build_dist()
        check("候选残留临时文件时拒绝发布，防止巡检过滤掩盖泄漏",
              bool(wiz.BUILD_DIST_WARNINGS) and not (snapshot / "forbidden.tmp").exists()
              and (entry / "SKILL.md").read_text(encoding="utf-8") == "v1")
        with mock.patch.object(wiz, "_prepare_snapshot", side_effect=source_changed):
            wiz.build_dist()
        check("复制后源内容变化时拒绝发布过时版本",
              bool(wiz.BUILD_DIST_WARNINGS) and (entry / "SKILL.md").read_text(encoding="utf-8") == "v1")
        doc.write_text("v2", encoding="utf-8")
        wiz.build_dist()
        check("故障消除后快照恢复并清除告警", not wiz.BUILD_DIST_WARNINGS and
              (entry / "SKILL.md").read_text(encoding="utf-8") == "v2")
        check("整个重建过程不改写真源私有数据", vault.read_text(encoding="utf-8") == "test-vault")

        old_password.unlink()
        old_password.write_text("rotated", encoding="utf-8")
        unowned = snapshot / "config" / "gateway.token"
        unowned.write_text("saved", encoding="utf-8")
        check("同名文件拆分后不可当作当前硬链接",
              wiz.check_deployment(False)[0]["status"] == "stale")
        previous_id = wiz._identity(snapshot)
        wiz.build_dist()
        old = [p for p in snapshot.parent.glob(".snapshot.previous-*") if wiz._identity(p) == previous_id]
        check("轮换后的旧硬链接和未托管的同名文件保留在原目录",
              len(old) == 1 and (old[0] / "config/db.password").read_text(encoding="utf-8") == "test-only"
              and (old[0] / "config/gateway.token").read_text(encoding="utf-8") == "saved"
              and not unowned.exists() and (snapshot / "config/db.password").samefile(old_password))


def _fake_update(manager):
    return lambda key, modifier: manager.set_value(key, modifier(manager.get_value(key)))


def test_safe_diagnostics(wiz, home):
    """异常可能携带文件名、配置片段和远端响应。核对控制台和返回的错误列表。"""
    src, host = home / "source", home / "client"
    src.mkdir()
    host.mkdir()
    doc = "---\nname: auto-skills\n---\n"
    (src / "SKILL.md").write_text(doc, encoding="utf-8")
    target = host / "auto-skills"
    marker = "PRIVATE-PROBE"
    failure = PermissionError(13, f"{marker}\n远端返回", str(home / marker))
    stdout, stderr = io.StringIO(), io.StringIO()
    with mock.patch.object(wiz, "SKILL_ROOT", src), \
            mock.patch.object(wiz, "KNOWN_AGENT_PATHS", [("Probe", host)]), \
            mock.patch.object(wiz, "BUILD_DIST_WARNINGS", []), \
            mock.patch.object(wiz, "CONNECT_FAILURES", []), \
            mock.patch.object(wiz, "PURGE_FAILURES", []), \
            mock.patch.object(wiz.config_manager, "set_value", return_value=True), \
            mock.patch.object(sys, "stdout", stdout), mock.patch.object(sys, "stderr", stderr):
        with mock.patch.object(wiz, "_publish_copy", side_effect=failure):
            connections = wiz.connect_agents()
        connection_error = stderr.getvalue()
        with mock.patch.object(wiz, "_preflight_host", side_effect=RuntimeError(marker)):
            errors = wiz.link_agents(mode="copy")["errors"]
        (target / "config").mkdir(parents=True)
        (target / "SKILL.md").write_text(doc, encoding="utf-8")
        password = target / "config/db.password"
        password.write_bytes(b"fixture")
        real_unlink = pathlib.Path.unlink

        def blocked(path, *args, **kwargs):
            if path == password:
                raise failure
            return real_unlink(path, *args, **kwargs)

        with mock.patch.object(pathlib.Path, "unlink", blocked):
            removed = wiz.purge_deployed_secrets()
        with mock.patch.object(wiz, "print_status", side_effect=RuntimeError(marker)), \
                mock.patch.object(sys, "argv", ["wizard_setup.py", "--status"]):
            rc = wiz.main()
        failures = list(wiz.CONNECT_FAILURES)
        purge = " ".join(wiz.PURGE_FAILURES)
    check("连接失败仅显示宿主、操作和系统错误类别",
          not connections and failures == ["Probe"] and "PermissionError 13" in connection_error
          and "写入权限" in connection_error and "Probe" in connection_error)
    check("清除受阻时保留副本原件并提示相对位置",
          not removed and password.read_bytes() == b"fixture" and "config/db.password" in purge
          and "PermissionError" in purge)
    check("异常原文不进入向导输出、连接和清理诊断",
          rc == 1 and "RuntimeError" in stderr.getvalue() and any("RuntimeError" in e for e in errors)
          and marker not in stdout.getvalue() + stderr.getvalue() + purge + " ".join(errors))

    # 用独立假模块替代整个私库入口，永不执行建库、提交或联网。
    private = mock.Mock(PROJECT_REL="PROJECT.md", TIMELINE_REL="TIMELINE.md")
    for result, code, hint in (
        (RuntimeError(marker), 1, "RuntimeError"),
        ({"reason": "dry-run", "plan": [marker]}, 0, "仅生成缺失入口"),
        ({"reason": marker, "error": marker}, 1, "核对仓库状态"),
        ({"reason": "no-git", "error": marker}, 1, "no-git"),
        ({"reason": "memory-directory", "error": marker}, 1, "目录设置"),
        ({"reason": "memory-config-location", "error": marker}, 1, "文件和目录链接"),
        ({"reason": "memory-config-unreadable", "error": marker}, 1, "读取权限"),
        ({"reason": "memory-config-invalid", "error": marker}, 1, "sync.enabled"),
        ({"committed": True, "reason": "history-blocked", "error": marker}, 1, "已生成本机提交"),
        ({"created": True, "pushed": "false", "error": marker}, 1, "未推送"),
        ({"created": True, "pushed": True, "preserved_entries": 2, "rebuild_hint": marker}, 0, "已有入口原样保留"),
        ({"created": True, "pushed": False, "preserved_entries": 1, "rebuild_hint": marker}, 1, "已有入口原样保留"),
    ):
        private.init.side_effect = [result]
        output = io.StringIO()
        with mock.patch.dict(sys.modules, {"private_repo": private}), \
                mock.patch.object(wiz, "SKILL_ROOT", src), \
                mock.patch.object(sys, "argv", ["wizard_setup.py", "--init-private-repo", "--dry-run"]), \
                mock.patch.object(sys, "stdout", output), mock.patch.object(sys, "stderr", output):
            rc = wiz.main()
        text = output.getvalue()
        pushed = isinstance(result, dict) and result.get("pushed") is True
        check(f"私库向导仅输出受控提示 {hint}", rc == code and hint in text
              and marker not in text and ("[OK]" in text) == pushed)
        if isinstance(result, dict) and str(result.get("reason")).startswith("memory-"):
            check("记忆配置预演失败时说明计划不可用，不推断现有仓库状态", "未生成初始化计划" in text)
        if hint in ("已有入口原样保留", "仅生成缺失入口"):
            check("手动重建提示先备份，区分本地重建和同步预演",
                  all(token in text for token in ("先备份", "private_repo.py project",
                                                  "private_repo.py timeline --for-sync",
                                                  "仅更新本机文件", "sync_evolution.py --plan")))


def test_scope(wiz, home):
    roots = [("A", home / ".a" / "skills"), ("B", home / ".b" / "skills")]
    for _, host in roots:
        host.mkdir(parents=True)
    src = home / "source"
    src.mkdir()
    (src / "SKILL.md").write_text("copy", encoding="utf-8")
    first, second = [p / "auto-skills" for _, p in roots]
    with mock.patch.object(wiz, "SKILL_ROOT", src), mock.patch.object(wiz, "KNOWN_AGENT_PATHS", roots), \
            mock.patch.object(wiz.config_manager, "update_value", _fake_update(wiz.config_manager)), \
            mock.patch.object(wiz.config_manager, "get_value", return_value=["B"]), \
            mock.patch.object(wiz.config_manager, "set_value", return_value=True) as save:
        for selection in ([], ["skills"], ["unknown"]):
            check(f"模糊或空范围 {selection} 不得扩展成所有宿主",
                  not wiz.connect_agents(selection) and not first.exists() and not second.exists())
        check("空范围不得覆盖连接配置", not save.called)
        (second / "config").mkdir(parents=True, exist_ok=True)
        outside = second / "config" / "db.password"
        outside.write_text("untouched", encoding="utf-8")
        result = wiz.deploy_agents([".a"])
        check("按宿主名分发只更新单个根", result["connected"] == ["A"] and
              (first / "SKILL.md").is_file() and outside.exists())
        check("子集同步保留其他连接", set(save.call_args.args[1]) == {"A", "B"})
        (second / "SKILL.md").write_text("---\nname: unrelated\n---\n", encoding="utf-8")
        foreign_id = wiz._identity(second)
        output = wiz.deploy_agents(["B"])
        check("陌生同名目录原样保留，拒绝分发和凭据清理",
              not output["connected"] and not output["purged"] and wiz._identity(second) == foreign_id
              and outside.read_text(encoding="utf-8") == "untouched" and bool(wiz.PURGE_FAILURES))
        link_result = wiz.link_agents(["B"], mode="link")
        check("拒绝陌生目录前不写锁文件、不创建私有区或快照",
              not (src / ".evolution").exists() and not (src / ".dist").exists()
              and set(second.parent.iterdir()) == {second})
        check("陌生同名目录不会改写为链接", any("无法确认旧副本" in text for text in link_result["errors"])
              and wiz._identity(second) == foreign_id and not wiz._is_link(second))
        foreign = home / "foreign"
        foreign.mkdir()
        sentinel = foreign / "db.password"
        sentinel.write_text("outside", encoding="utf-8")
        config = first / "config"
        directory_link(config, foreign)
        wiz.purge_deployed_secrets(False)
        check("清理不得穿越 config 目录联接", sentinel.exists())


_DEPLOY_WORKER = r"""
import sys
import time
from pathlib import Path

sys.path.insert(0, "scripts")
import wizard_setup as wizard
role = sys.argv[1]
sys.argv = ["wizard_setup.py", "--deploy"]
signals = Path.cwd().parent


def wait_for(name, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if (signals / name).exists():
            return True
        time.sleep(0.01)
    return False


if role == "first":
    check = wizard.check_deployment

    def verify(*args, **kwargs):
        if "suppress_ok" not in kwargs:
            return check(*args, **kwargs)
        (signals / "checking").touch()
        if not wait_for("started", 20):
            raise RuntimeError("第二个进程未启动")
        if wait_for("moving", 1):
            raise RuntimeError("最终巡检尚未结束，另一进程已移走正式入口")
        result = check(*args, **kwargs)
        (signals / "checked").touch()
        return result

    wizard.check_deployment = verify
else:
    if not wait_for("checking", 20):
        raise RuntimeError("第一个进程尚未开始巡检")
    move = wizard._move

    def publish(src, dst, expected):
        move(src, dst, expected)
        if src.name in ("snapshot", "auto-skills"):
            (signals / "moving").touch()

    wizard._move = publish
    (signals / "started").touch()
sys.exit(wizard.main())
"""


def _cli_fixture(home):
    repo = home / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    for name in ("wizard_setup.py", "runtime_io.py", "config_manager.py"):
        (scripts / name).write_bytes((SCRIPT.parent / name).read_bytes())
    (scripts / "__init__.py").write_text("", encoding="utf-8")
    doc = "---\nname: auto-skills\n---\n"
    (repo / "SKILL.md").write_text(doc, encoding="utf-8")
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), AUTO_SKILLS_SYNC_DISABLE="1")
    return repo, env


def _cli(repo, env, *args, script="scripts/wizard_setup.py"):
    return subprocess.run([sys.executable, "-B", "-X", "utf8", str(script), *args],
                          cwd=repo, env=env, timeout=45, capture_output=True,
                          text=True, encoding="utf-8", errors="replace")


def test_previous_purge(wiz, home):
    """发布成功和旧凭据清除成功是两个结果，后续巡检不能把第二个结果冲掉。"""
    cases = [("link", ["--link", "--mode", "link", "--agent", "codex"])]
    if wiz.config_manager.yaml is None:
        skip("副本发布后清理", "缺 pyyaml，无法验证连接配置的成功写入")
    else:
        cases.extend([("copy", ["--link", "--mode", "copy", "--agent", "codex"]),
                      ("connect", ["--connect-agents", "--agent", "codex"]),
                      ("deploy", ["--deploy"]), ("auto", ["--auto"])])
    for label, args in cases:
        work = home / label
        repo, env = _cli_fixture(work)
        (repo / "config").mkdir()
        (repo / "config/config.yaml").write_bytes(b"database:\n  enabled: false\n")
        host = work / ".codex/skills"
        target = host / "auto-skills"
        earlier = host / (".auto-skills.previous-" + "1" * 32)
        for path in (target, earlier):
            (path / "config").mkdir(parents=True)
            (path / "SKILL.md").write_bytes((repo / "SKILL.md").read_bytes())
            (path / "notes.md").write_bytes(b"personal")
        (earlier / "config/db.password").write_bytes(b"earlier fixture")
        blocked = target / "config/db.password"
        if os.name == "nt":
            blocked.write_bytes(b"current fixture")
            blocked.chmod(stat.S_IREAD)
        else:
            # 即使测试以 root 身份运行，也必须拒绝删除同名目录。
            blocked.mkdir()
            (blocked / "note").write_bytes(b"current fixture")
        (repo / ".evolution").mkdir()
        marker = repo / ".evolution/preserved"
        marker.write_bytes(b"source fixture")
        proc = _cli(repo, env, *args)
        text = proc.stdout + proc.stderr
        saved = [p for p in host.glob(".auto-skills.previous-*") if p != earlier]
        check(f"{label} 发布成功后旧副本清理失败须单独报错",
              proc.returncode == 1 and "[OK]" not in text and "新版已发布" in text
              and "旧副本凭据清除失败" in text and "Codex CLI" in text
              and len(saved) == 1 and saved[0].name in text and str(saved[0]) not in text
              and "current fixture" not in text)
        if len(saved) != 1:
            continue
        retained = saved[0] / "config/db.password"
        if os.name == "nt":
            retained.chmod(stat.S_IREAD | stat.S_IWRITE)
        else:
            retained = retained / "note"
        check(f"{label} 不回滚新入口，不越界触碰以往备份及真源",
              (target / "scripts/wizard_setup.py").read_bytes() == SCRIPT.read_bytes()
              and not (target / "config/db.password").exists()
              and retained.read_bytes() == b"current fixture"
              and (saved[0] / "notes.md").read_bytes() == b"personal"
              and (earlier / "config/db.password").read_bytes() == b"earlier fixture"
              and marker.read_bytes() == b"source fixture"
              and _cli(repo, env, "--check-deploy", "--agent", "codex").returncode == 0)


def test_connect_without_base(wiz, home):
    """连接清单在发布后写入私有覆盖层，公共源文件的集合不应随之变化。"""
    yaml = wiz.config_manager.yaml
    if yaml is None:
        skip("缺基础层的首次连接", "缺 pyyaml，无法验证连接配置")
        return
    codex = next(name for name, path in wiz.KNOWN_AGENT_PATHS if path.parent.name == ".codex")
    for label, args in (("full", ["--connect-agents"]),
                        ("targeted", ["--link", "--mode", "copy", "--agent", "codex"]),
                        ("mixed", ["--deploy"])):
        work = home / label
        repo, env = _cli_fixture(work)
        copy = work / ".codex/skills/auto-skills"
        copy.parent.mkdir(parents=True)
        config = repo / "config/config.yaml"
        override = repo / ".evolution/config.yaml"
        expected = {"agent_connections": {"connected_agents": [codex]}}
        if label != "full":
            sample = config.with_name("config.example.yaml")
            sample.parent.mkdir()
            sample.write_bytes(b"database:\n  enabled: false\nproject_label: from-sample\n")
            override.parent.mkdir()
            override.write_bytes(b"custom: keep\nagent_connections:\n  connected_agents: [Other]\n")
            expected["custom"] = "keep"
            expected["agent_connections"]["connected_agents"].insert(0, "Other")
        if label == "mixed":
            copy.mkdir()
            (copy / "SKILL.md").write_bytes((repo / "SKILL.md").read_bytes())
            (work / ".zcode/skills").mkdir(parents=True)
            linked = _cli(repo, env, "--link", "--mode", "link", "--agent", "zcode")
            check("混合部署预置共享快照不创建基础配置", linked.returncode == 0 and not config.exists())
        old = _entry_manifest(wiz, work)
        preview = _cli(repo, env, *args, "--dry-run")
        check(f"{label} 连接前预览保留缺失的基础层",
              preview.returncode == 0 and _entry_manifest(wiz, work) == old)
        proc = _cli(repo, env, *args)
        state = _cli(repo, env, "--check-deploy")
        check(f"{label} 首次连接后所有入口即时通过核对",
              proc.returncode == state.returncode == 0 and (copy / "SKILL.md").is_file()
              and not config.exists() and not (copy / ".evolution").exists())
        check(f"{label} 仅回写连接清单并保留原有私有配置",
              override.is_file() and yaml.safe_load(override.read_text(encoding="utf-8")) == expected)
        if label in ("full", "mixed"):
            setup = _cli(repo, env, "--auto")
            check(f"{label} 显式首次引导仍正常初始化并分发基础配置",
                  setup.returncode == 0 and config.is_file()
                  and _cli(repo, env, "--check-deploy").returncode == 0)
            if label == "mixed":
                final = yaml.safe_load(override.read_text(encoding="utf-8"))
                check("以后首次初始化读取范本，先前的私有增量仍保留",
                      final.get("project_label") == "from-sample" and final.get("custom") == "keep")


def test_setup_refresh(wiz, home):
    """自动引导只补自己缺失的基础配置，在切换前后均检查旧快照是否被编辑。"""
    if wiz.config_manager.yaml is None:
        skip("自动引导补配置", "缺 pyyaml，无法初始化基础配置")
        return
    repo, env = _cli_fixture(home)
    entry = home / ".codex/skills/auto-skills"
    entry.parent.mkdir(parents=True)
    linked = _cli(repo, env, "--link", "--mode", "link")
    snap = repo / ".dist/snapshot"
    check("冷启动先创建共享入口", linked.returncode == 0 and entry.samefile(snap))
    if linked.returncode:
        return
    meta = wiz._metadata(snap)
    state = (wiz._identity(snap), meta.read_bytes(), _entry_manifest(wiz, snap))
    saved = home / "saved.json"
    for target in (snap, entry):
        path = wiz._metadata(target)
        path.rename(saved)
        try:
            proc = _cli(repo, env, "--auto")
            check(f"缺少 {target.name} 记录时不自动覆盖或补造记录",
                  proc.returncode == 1 and "--deploy --dry-run" in proc.stderr and not path.exists()
                  and _entry_manifest(wiz, snap) == state[2] and wiz._identity(snap) == state[0])
        finally:
            saved.rename(path)

    prepare, move = wiz._prepare_snapshot, wiz._move

    def before_switch(stage):
        prepare(stage)
        (snap / "notes.md").write_bytes(b"before")

    def after_switch(src, dst, expected):
        move(src, dst, expected)
        if dst == snap and ".stage-" in src.name:
            previous, = snap.parent.glob(".snapshot.previous-*")
            (previous / "notes.md").write_bytes(b"after")

    for label, hook, inject in (("before", "_prepare_snapshot", before_switch),
                                ("after", "_move", after_switch)):
        with mock.patch.object(wiz, "SKILL_ROOT", repo), \
                mock.patch.object(wiz, "KNOWN_AGENT_PATHS", [("Codex", entry.parent)]), \
                mock.patch.object(wiz, hook, inject), mock.patch.object(sys, "stderr", io.StringIO()) as err:
            ok = wiz._refresh_setup_snapshot()
        note = snap / "notes.md"
        check(f"引导切换 {label} 时编辑原件，保持原快照及新资料",
              not ok and "--deploy --dry-run" in err.getvalue() and entry.samefile(snap)
              and wiz._identity(snap) == state[0] and meta.read_bytes() == state[1]
              and note.is_file() and note.read_bytes() == label.encode()
              and not list(snap.parent.glob(".snapshot.stage-*")))
        if not note.is_file():
            return
        note.rename(home / f"saved-{label}.md")
    # 失败后基础配置已在真源。下一次显式引导仍应完成上次未能执行的同步。
    retry = _cli(repo, env, "--auto", script=entry / "scripts/wizard_setup.py")
    check("核对并移出改动后可从客户端脚本重试首次引导",
          retry.returncode == 0 and wiz._identity(snap) != state[0] and entry.samefile(snap)
          and (entry / "config/config.yaml").read_bytes() == (repo / "config/config.yaml").read_bytes()
          and _cli(repo, env, "--check-deploy").returncode == 0)


def test_deploy_pair(wiz, home, *, shared):
    """两个真实命令在最终巡检处会合，覆盖链接和独立副本的发布窗口。"""
    if not shared and wiz.config_manager.yaml is None:
        skip("独立副本并发部署", "缺 pyyaml，无法保存实物副本连接清单")
        return
    repo, env = _cli_fixture(home)
    host = home / ".codex" / "skills"
    host.mkdir(parents=True)
    (repo / "config").mkdir()
    (repo / "config/config.yaml").write_text("is_configured: true\n", encoding="utf-8")
    setup = _cli(repo, env, "--link", "--mode", "link" if shared else "copy")
    target = host / "auto-skills"
    label = "共享快照" if shared else "独立副本"
    check(f"双进程夹具已建立{label}",
          setup.returncode == 0 and target.is_dir() and wiz._is_link(target) == shared, setup.stderr[-180:])
    if setup.returncode:
        return
    jobs, results = [], []
    try:
        for role in ("first", "second"):
            jobs.append(subprocess.Popen(
                [sys.executable, "-B", "-X", "utf8", "-c", _DEPLOY_WORKER, role], cwd=repo, env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace"))
        for process in jobs:
            output = process.communicate(timeout=60)[0]
            results.append((process.returncode, output[-140:]))
    finally:
        for process in jobs:
            if process.poll() is None:
                process.kill()
                process.communicate()
    check(f"{label}两次部署从恢复到巡检全程互斥",
          all(rc == 0 for rc, _ in results) and (home / "checked").exists()
          and (home / "moving").exists() and (target / "SKILL.md").is_file(),
          results if any(rc for rc, _ in results) else "")


def test_keep_snapshot(wiz, home):
    repo, env = _cli_fixture(home)
    (home / ".codex/skills").mkdir(parents=True)
    config = repo / "config/config.yaml"
    config.parent.mkdir()
    config.write_bytes(b"# unique local setting\r\nis_configured: true\r\n")
    private = repo / ".evolution/config.yaml"
    private.parent.mkdir()
    private.write_bytes(b"# private setting\ndatabase:\n  enabled: false\n")
    local = (config.read_bytes(), private.read_bytes())
    active = repo / ".dist/snapshot"
    first = _cli(repo, env, "--link", "--mode", "link")
    if first.returncode:
        check("保留旧快照夹具创建", False, first.stderr[-200:])
        return
    old = wiz._identity(active)
    (repo / "SKILL.md").write_text("---\nname: auto-skills\n---\nnew\n", encoding="utf-8")
    args = ("--deploy", "--mode", "link", "--keep-previous")
    preview = _cli(repo, env, *args, "--dry-run")
    wrong = _cli(repo, env, "--deploy", "--mode", "copy", "--keep-previous")
    check("保留旧快照预演只读，不接受副本模式",
          preview.returncode == 0 and "保留" in preview.stdout and wrong.returncode == 2
          and wiz._identity(active) == old and not list(active.parent.glob(".snapshot.previous-*")))
    result = _cli(repo, env, *args)
    backups = [p for p in active.parent.glob(".snapshot.previous-*") if wiz._identity(p) == old]
    check("可选保留上一份完好受管快照，配置字节和私有区链接不变",
          result.returncode == 0 and len(backups) == 1 and wiz._identity(active) != old
          and b"new" not in (backups[0] / "SKILL.md").read_bytes()
          and b"new" in (active / "SKILL.md").read_bytes()
          and (config.read_bytes(), private.read_bytes()) == local
          and all((p / "config/config.yaml").read_bytes() == local[0]
                  and (p / ".evolution").samefile(private.parent) for p in (active, backups[0])),
          result.stderr[-180:])


def test_agent_cli(wiz, home):
    repo, env = _cli_fixture(home)
    targets = {name: home / ("." + name) / "skills" / "auto-skills"
               for name in ("codex", "agents", "dsh", "workbuddy-ai", "claude", "cursor", "zcode", "gemini")}
    for entry in targets.values():
        entry.parent.mkdir(parents=True)
    status = _cli(repo, env, "--status")
    diagnostic = _cli(repo, env, "--check-deploy")
    has_yaml = wiz.config_manager.yaml is not None
    check("空环境提供首次连接示例，不误报已部署项目全部一致",
          diagnostic.returncode == 0 and "--link --dry-run --agent codex" in diagnostic.stdout
          and "[OK]" not in diagnostic.stdout and not (repo / ".dist").exists())
    if has_yaml:
        check("配置状态也提供首次连接示例",
              status.returncode == 0 and "--link --dry-run --agent codex" in status.stdout)
    else:
        check("缺 pyyaml 的状态查询给出依赖提示", status.returncode == 1 and "pyyaml" in status.stderr)
    (repo / "config").mkdir()
    (repo / "config/config.yaml").write_text("is_configured: true\n", encoding="utf-8")
    selection = ("--link", "--agent", "CODEX", "--agent", ".zcode", "--agent", "codex")
    preview = _cli(repo, env, *selection, "--dry-run")
    check("定向预演仅展示所选入口并说明共享影响",
          preview.returncode == 0 and all(n in preview.stdout for n in ("Codex", "ZCode", "所有指向"))
          and "Cursor" not in preview.stdout and not any(t.exists() for t in targets.values()))
    linked = _cli(repo, env, *selection)
    snapshot = repo / ".dist/snapshot"
    check("可重复 --agent，去重后仅连接指定的两个入口",
          linked.returncode == 0 and {k for k, t in targets.items() if t.exists()} == {"codex", "zcode"}
          and all(targets[k].samefile(snapshot) for k in ("codex", "zcode")))
    if linked.returncode:
        return
    # 不参与本轮的实物副本含历史凭据。定向连接、转副本和巡检都必须保持范围。
    protected = targets["workbuddy-ai"]
    credential = protected / "config/db.password"
    credential.parent.mkdir(parents=True)
    credential.write_bytes(b"other-client")
    (protected / "SKILL.md").write_bytes((repo / "SKILL.md").read_bytes())
    converted = _cli(repo, env, "--unlink", "--agent", "zcode")
    copied = _cli(repo, env, "--connect-agents", "--agent", "dsh")
    audit = _cli(repo, env, "--check-deploy", "--agent", "zcode", "--agent", "dsh")
    check("定向转副本与巡检不触碰未选中的历史副本",
          converted.returncode == audit.returncode == 0 and "WorkBuddy" not in audit.stdout
          and credential.read_bytes() == b"other-client" and targets["codex"].samefile(snapshot)
          and targets["zcode"].is_dir() and not wiz._is_link(targets["zcode"]))
    if has_yaml:
        check("只能建立指定的独立副本",
              copied.returncode == 0 and targets["dsh"].is_dir() and not wiz._is_link(targets["dsh"]))
    else:
        check("缺 pyyaml 时定向连接不产生副本",
              copied.returncode == 1 and "pyyaml" in copied.stderr and not targets["dsh"].exists())
        skip("定向连接保存", "缺 pyyaml，无法保存独立副本清单")
    foreign = targets["cursor"]
    foreign.mkdir()
    (foreign / "memo").write_bytes(b"personal")
    detail = _cli(repo, env, "--status") if has_yaml else _cli(repo, env, "--check-deploy", "--agent", "cursor")
    check("未托管的同名目录明确标为未连接、不可覆盖",
          "未连接，无法确认归属，不可覆盖" in detail.stdout and (foreign / "memo").read_bytes() == b"personal")
    (repo / "new.md").write_bytes(b"source change")
    verify = _cli(repo, env, "--check-deploy", "--agent", "codex")
    check("版本落后时先给出修复预演命令",
          verify.returncode == 1 and "--deploy --dry-run" in verify.stdout)


def _entry_manifest(wiz, home):
    """记录文件内容和目录身份。不要沿 junction 反复进入共享快照和私有区。"""
    manifest = {}
    for current, dirs, files in os.walk(home, followlinks=False):
        for name in dirs[:] + files:
            path = pathlib.Path(current) / name
            if wiz._is_link(path):
                if name in dirs:
                    dirs.remove(name)
                content = os.readlink(path)
            else:
                content = path.read_bytes() if name in files else None
            manifest[path.relative_to(home)] = (wiz._identity(path), content)
    return manifest


def test_wizard_script_paths(wiz, home):
    """从短工作目录启动长路径脚本，避免 Windows 创建子进程时先拒绝过长的 cwd。"""
    location = home / "中文 path"
    while len(str(location)) < 270:
        location /= "installation-segment"
    repo, env = _cli_fixture(location)
    env.pop("PYTHONPATH", None)
    script = repo / "scripts/wizard_setup.py"
    before = _entry_manifest(wiz, home)

    def launch(*args, package=False):
        return subprocess.run([sys.executable, "-B", "-X", "utf8", *args], cwd=home,
                              env=dict(env, PYTHONPATH=str(repo)) if package else env,
                              capture_output=True, timeout=45)

    relative = os.path.relpath(script, home)
    imported = launch("-c", "import sys; before = list(sys.path); import scripts.wizard_setup; "
                      "assert sys.path == before", package=True)
    module = launch("-m", "scripts.wizard_setup", "--check-deploy", package=True)
    check("从长路径包导入向导不改变调用者的模块搜索目录",
          imported.returncode == module.returncode == 0 and module.stdout
          and before == _entry_manifest(wiz, home))
    # 其他平台也重放 Windows 的空目录首项，确保该分支确实执行。
    empty = "import runpy, sys; sys.argv.pop(0); sys.path[0] = ''; runpy.run_path(sys.argv[0], run_name='__main__')"
    for label, args in (("绝对路径", (str(script),)), ("相对路径", (relative,)),
                        ("空搜索首项", ("-c", empty, relative))):
        proc = launch(*args, "--check-deploy")
        check(f"含空格中文长路径向导通过{label}启动，查询与包入口一致",
              proc.returncode == 0 and proc.stdout == module.stdout and before == _entry_manifest(wiz, home),
              "" if proc.returncode == 0 else proc.stderr.decode("utf-8", "replace")[-120:])


def test_copy_config_guard(wiz, home):
    """有副本时先验证连接清单。纯链接不写配置，异常配置也不妨碍恢复该入口。"""
    yaml = wiz.config_manager.yaml
    if yaml is None:
        skip("副本连接配置预检", "缺 pyyaml，无法验证覆盖层结构")
        return
    repo, env = _cli_fixture(home)
    codex = next(name for name, path in wiz.KNOWN_AGENT_PATHS if path.parent.name == ".codex")
    copy = home / ".codex/skills/auto-skills"
    link = home / ".zcode/skills/auto-skills"
    for root in (copy, link):
        root.parent.mkdir(parents=True)
    setup = ("--link", "--mode", "copy", "--agent", "codex")
    linked = ("--link", "--mode", "link", "--agent", "zcode")
    if _cli(repo, env, *setup).returncode or _cli(repo, env, *linked).returncode:
        check("预置副本和共享入口", False)
        return
    override = repo / ".evolution/config.yaml"
    source = repo / "next.md"
    source.write_bytes(b"upgrade")
    (copy / "config").mkdir(exist_ok=True)
    (copy / "config/gateway.token").write_bytes(b"test fixture")
    (copy / "notes.md").write_bytes(b"personal")
    for args, value in ((setup, "null"), (("--deploy", "--mode", "copy"), "[7]"),
                        (("--deploy",), "[{key: private-test-marker}]")):
        override.write_text("agent_connections:\n  connected_agents: " + value + "\n", encoding="utf-8")
        before = _entry_manifest(wiz, home)
        for extra in (("--dry-run",), ()):
            proc = _cli(repo, env, *args, *extra)
            check(f"连接清单损坏时 {' '.join(args + extra)} 不切换入口或清理旧副本",
                  proc.returncode == 1 and "agent_connections.connected_agents" in proc.stderr
                  and "private-test-marker" not in proc.stderr + proc.stdout
                  and "Traceback" not in proc.stderr and before == _entry_manifest(wiz, home))

    prior = override.read_bytes()
    check("纯链接更新与略过既有链接的复制命令不写连接清单",
          _cli(repo, env, *linked).returncode == 0 and (link / "next.md").is_file()
          and _cli(repo, env, "--link", "--mode", "copy", "--agent", "zcode").returncode == 0
          and link.samefile(repo / ".dist/snapshot") and override.read_bytes() == prior)

    # 两次重命名之间旧副本暂时缺位。此时若配置被改坏，预演应同时报告恢复和配置问题。
    override.write_bytes(b"agent_connections: {connected_agents: []}\n")
    original = wiz._identity(copy)
    worker = home / "interrupt.py"
    worker.write_text("""import os, sys
sys.path.insert(0, 'scripts')
import wizard_setup as wizard
move = wizard._move
def cut(src, dst, expected):
    move(src, dst, expected)
    if src.name == 'auto-skills':
        os._exit(73)
wizard._move = cut
sys.exit(wizard.main())
""", encoding="utf-8")
    crash = _cli(repo, env, *setup, script=worker)
    override.write_bytes(prior)
    before = _entry_manifest(wiz, home)
    for args in (setup, ("--deploy",)):
        plan = _cli(repo, env, *args, "--dry-run")
        check(f"中断后的 {' '.join(args)} 预演保留恢复记录并检查连接清单",
              crash.returncode == 73 and not copy.exists() and plan.returncode == 1
              and "恢复" in plan.stdout and "agent_connections.connected_agents" in plan.stderr
              and before == _entry_manifest(wiz, home))
    retry = _cli(repo, env, "--deploy")
    check("允许恢复旧副本，修正连接配置前不重新分发",
          retry.returncode == 1 and wiz._identity(copy) == original and not wiz._record(copy).get("pending")
          and (copy / "config/gateway.token").is_file() and override.read_bytes() == prior)
    override.write_bytes(b"saved: &old {connected_agents: [Other]}\nmirror: *old\nagent_connections: *old\n")
    proc = _cli(repo, env, "--deploy")
    current = yaml.safe_load(override.read_bytes())
    backups = list(copy.parent.glob(".auto-skills.previous-*"))
    check("修正后重试更新副本并保留用户备注与未修改的配置别名",
          proc.returncode == 0 and (copy / "next.md").is_file() and len(backups) == 1
          and (backups[0] / "notes.md").read_bytes() == b"personal"
          and not (backups[0] / "config/gateway.token").exists()
          and current["saved"] is current["mirror"] and current["saved"]["connected_agents"] == ["Other"]
          and current["agent_connections"]["connected_agents"] == ["Other", codex])


def test_record_drift(wiz, home):
    """管理记录应与已交付内容比对。源端更新、旧安装和已卸载入口单独处理。"""
    repo, env = _cli_fixture(home)
    roots = [(name, home / f".{name}" / "skills") for name in ("codex", "zcode")]
    for _, host in roots:
        host.mkdir(parents=True)
    link, copy = [host / "auto-skills" for _, host in roots]
    snapshot = repo / ".dist/snapshot"
    with mock.patch.object(wiz, "SKILL_ROOT", repo), mock.patch.object(wiz, "KNOWN_AGENT_PATHS", roots):
        created = wiz.link_agents(["codex"], mode="link")
        with wiz._destination(copy) as data:
            wiz._publish_copy(copy, data)
        check("记录巡检夹具已创建共享快照和实体副本",
              not created["errors"] and link.samefile(snapshot) and not wiz._is_link(copy))

        def rows():
            return wiz.check_deployment(False)

        for kind, root, index in (("snapshot", snapshot, 0), ("link", link, 0), ("copy", copy, 1)):
            path = wiz._metadata(root)
            raw = path.read_bytes()
            record = json.loads(raw)
            good = ("linked", "ok")[index]
            path.unlink()
            legacy = rows()[index]["status"]
            neutral = {key: record[key] for key in ("target", "parent", "version")}
            path.write_text(json.dumps(neutral), encoding="utf-8")
            check(f"{kind} 无记录旧版和失败恢复留下的空记录仍可使用",
                  legacy == rows()[index]["status"] == good)
            # 标准 json.loads 会取后一个版本号，掩盖前一个矛盾值并覆盖原记录。
            path.write_bytes(b'{"version": 2,' + raw[1:])
            before = _entry_manifest(wiz, home)
            result = rows()[index]
            audit = _cli(repo, env, "--check-deploy", "--agent", roots[index][0])
            preview = _cli(repo, env, "--deploy", "--dry-run")
            check(f"{kind} 重复字段保留现场，提示核对原始记录而非误报链接失效",
                  result["status"] == "broken" and result.get("invalid_record") == str(path)
                  and not result.get("pending") and audit.returncode == preview.returncode == 1
                  and path.name in audit.stdout and "不能自动恢复" in audit.stdout and "备份" in audit.stdout
                  and "--deploy --dry-run" not in audit.stdout and "链接失效" not in audit.stdout
                  and path.name in preview.stdout and before == _entry_manifest(wiz, home))
            if kind == "copy":
                deploy = _cli(repo, env, "--deploy")
                check("遇损坏部署记录时实际更新也保留原件和入口",
                      deploy.returncode == 1 and before == _entry_manifest(wiz, home))
            for field, value in (("id", wiz._identity(repo)), ("checksum", "a" * 64)):
                path.write_text(json.dumps(dict(record, **{field: value})), encoding="utf-8")
                before = _entry_manifest(wiz, home)
                result = rows()[index]
                audit = _cli(repo, env, "--check-deploy", "--agent", roots[index][0])
                hint = ".auto-skills.autoskills.json" if kind == "link" else "--deploy --dry-run"
                check(f"{kind} 的 {field} 漂移可定位且只读巡检不改写",
                      result["status"] == "stale" and result.get("record_issues") == {kind: field}
                      and audit.returncode == 1 and "部署记录" in audit.stdout and hint in audit.stdout
                      and "[OK]" not in audit.stdout and before == _entry_manifest(wiz, home))
            if kind == "link":
                preview = _cli(repo, env, "--deploy", "--dry-run")
                check("链接记录异常时预演不承诺用重建快照修复",
                      preview.returncode == 1 and "部署记录" in preview.stdout
                      and before == _entry_manifest(wiz, home))
                if wiz.config_manager.yaml is not None:
                    status = _cli(repo, env, "--status")
                    check("状态命令提示链接记录异常并保持只读",
                          status.returncode == 0 and "链接部署记录" in status.stdout
                          and before == _entry_manifest(wiz, home))
                backup = home / "saved-link-record.json"
                path.rename(backup)
                audit = _cli(repo, env, "--check-deploy", "--agent", "codex")
                check("已确认链接正确时单独移出记录备份即可恢复巡检",
                      audit.returncode == 0 and "[OK]" in audit.stdout and link.samefile(snapshot)
                      and backup.exists() and not path.exists())
            if kind == "copy":
                secret = copy / "config/db.password"
                secret.parent.mkdir(exist_ok=True)
                secret.write_bytes(b"fixture")
                check("记录漂移不能掩盖副本凭据泄漏", rows()[index]["status"] == "leaked")
                secret.unlink()
            path.write_bytes(raw)
        parked = link.with_name("removed-link")
        link.rename(parked)
        meta = wiz._metadata(snapshot)
        raw = meta.read_bytes()
        meta.write_bytes(b'{"version":2,' + raw[1:])
        before = _entry_manifest(wiz, home)
        preview = _cli(repo, env, "--deploy", "--dry-run")
        copies_only = _cli(repo, env, "--deploy", "--mode", "copy", "--dry-run")
        audit = _cli(repo, env, "--check-deploy", "--agent", "zcode")
        check("卸载最后一个链接后全量预演仍核验快照记录，定向副本不受影响",
              preview.returncode == 1 and meta.name in preview.stdout and "--mode copy" in preview.stdout
              and audit.returncode == copies_only.returncode == 0 and before == _entry_manifest(wiz, home))
        meta.write_bytes(raw)
        parked.rename(link)
        (repo / "source-update.md").write_bytes(b"next")
        check("仅源码更新不会误报已提交的管理记录漂移",
              all(r["status"] == "stale" and not r.get("record_issues") for r in rows()))
        copy.rename(copy.with_name("removed"))
        check("实体副本已卸载时不凭遗留记录重建入口",
              rows()[1]["status"] == "missing" and not copy.exists())


def _launcher_keeps_cwd(home, env):
    """虚拟环境启动器可能持有旧目录。独立证明子进程已离开、父进程仍占用且退出即释放。"""
    if os.name != "nt":
        return False
    source = home / "launcher-probe"
    moved = home / "launcher-moved"
    source.mkdir()
    program = """
import os, sys
before = os.getcwd()
os.chdir(sys.argv[1])
assert os.path.samefile(os.getcwd(), sys.argv[1])
try:
    os.rename(before, sys.argv[2])
except OSError as error:
    print(os.getppid(), error.winerror)
"""
    with subprocess.Popen([sys.executable, "-B", "-c", program, str(home), str(moved)],
                          cwd=source, env=env, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as proc:
        output, _ = proc.communicate(timeout=20)
    if proc.returncode or output.split() != [str(proc.pid), "32"]:
        return False
    source.rename(moved)
    return moved.is_dir()


def test_installed_cli(wiz, home):
    """核实客户端脚本所使用的源码。旧快照可升级，独立副本不能反向分发。"""
    repo, env = _cli_fixture(home)
    names = ("codex", "agents", "dsh", "gemini", "workbuddy-ai", "zcode")
    entries = {n: home / ("." + n) / "skills" / "auto-skills" for n in names}
    for entry in entries.values():
        entry.parent.mkdir(parents=True)
    marker = repo / "release.txt"
    marker.write_bytes(b"original")
    source_vault = repo / ".evolution"
    source_vault.mkdir()
    sentinel = source_vault / "private.fixture"
    sentinel.write_bytes(b"private")
    setup = _cli(repo, env, "--link", "--mode", "link")
    snap = repo / ".dist" / "snapshot"
    check("无 Git 的普通解压目录可为六个入口创建共享快照",
          setup.returncode == 0 and all(p.samefile(snap) for p in entries.values()), setup.stderr[-120:])
    if setup.returncode:
        return
    # 模拟旧安装。没有部署记录时，固定目录布局与旧式 .evolution 目录联接仍可确认真源。
    wiz._metadata(snap).rename(home / "initial-record.json")
    pinned = _launcher_keeps_cwd(home, env)
    for start, data in ((snap, b"from-snapshot"), (entries["codex"], b"from-client")):
        marker.write_bytes(data)
        old = (wiz._identity(snap), wiz._record(snap), _entry_manifest(wiz, snap))
        outcome = _cli(start, env, "--deploy")
        if pinned and outcome.returncode:
            check("启动器占用工作目录须明确提示切回源码，六个入口与旧快照原样可用",
                  outcome.returncode == 1 and "切回源码目录" in outcome.stderr
                  and "PermissionError 32" in outcome.stderr and "[OK]" not in outcome.stdout
                  and old == (wiz._identity(snap), wiz._record(snap), _entry_manifest(wiz, snap))
                  and all(p.samefile(snap) for p in entries.values())
                  and sentinel.read_bytes() == b"private")
            # 仍运行同一 Python 和同一已安装脚本，只改变进程的启动目录。
            outcome = _cli(repo, env, "--deploy", script=start / "scripts/wizard_setup.py")
        check("从快照或客户端脚本启动会更新原始快照",
              outcome.returncode == 0 and str(repo) in outcome.stdout
              and all(p.samefile(snap) and (p / marker.name).read_bytes() == data for p in entries.values())
              and not (snap / ".dist").exists() and sentinel.read_bytes() == b"private", outcome.stderr[-120:])
    converted = _cli(repo, env, "--unlink", "--agent", "dsh")
    local = entries["dsh"]
    check("取得一份与共享入口并存的独立副本", converted.returncode == 0 and not wiz._is_link(local))
    if converted.returncode:
        return
    local_vault = local / ".evolution"
    local_vault.mkdir()
    (local_vault / "config.yaml").write_text("is_configured: true\n", encoding="utf-8")
    (local_vault / "personal.fixture").write_bytes(b"client-owned")
    private = _entry_manifest(wiz, local.parent)
    clean = _cli(repo, env, "--check-deploy", "--agent", "dsh")
    check("有本机私有区的受管副本可只读巡检",
          clean.returncode == 0 and "本机私有区" in clean.stdout
          and _entry_manifest(wiz, local.parent) == private)
    marker.write_bytes(b"newer source")
    stale = _cli(repo, env, "--check-deploy", "--agent", "dsh")
    blocked = _cli(repo, env, "--link", "--agent", "dsh")
    check("版本落后时保护本机私有区，并给出备份与定向刷新步骤",
          stale.returncode == blocked.returncode == 1 and "备份" in stale.stdout
          and "--connect-agents --agent dsh --dry-run" in stale.stdout
          and _entry_manifest(wiz, local.parent) == private)

    def refused(path, args, token):
        before = _entry_manifest(wiz, home)
        proc = _cli(path, env, *args)
        text = proc.stdout + proc.stderr
        return (proc.returncode == 1 and token in text and "--check-deploy" in text
                and "Traceback" not in text and _entry_manifest(wiz, home) == before)

    status = _cli(local, env, "--status")
    check("独立副本状态说明如何回到源码目录",
          status.returncode == 0 and "独立副本" in status.stdout and "--check-deploy" in status.stdout)
    for args in (("--deploy",), ("--deploy", "--dry-run"), ("--auto",), ("--check-deploy",),
                 ("--connect-agents", "--agent", "zcode"), ("--link", "--agent", "codex"),
                 ("--unlink", "--agent", "gemini")):
        check(f"独立副本禁止反向分发或初始化 {' '.join(args)}", refused(local, args, "独立副本"))
    wiz._metadata(local).rename(home / "copy-record.json")
    check("旧版副本仅有本机配置时仍不会生成第二份部署", refused(local, ("--deploy",), "源码目录"))
    shared = snap / ".evolution"
    shared.rename(snap / "saved-vault-link")
    check("快照私有联接缺失时拒绝引导，无配置初始化", refused(snap, ("--auto",), "真源"))
    other = home / "unrelated"
    other.mkdir()
    directory_link(shared, other)
    check("快照联接错指时不触碰其他目录", refused(entries["codex"], ("--deploy",), "真源"))
    check("快照损坏时帮助仍能打开", _cli(snap, env, "--help").returncode == 0)


def test_installed_source(wiz, home):
    """已知客户端中的真正源码可以给其他宿主分发，但不能覆盖自己。"""
    repo, env = _cli_fixture(home)
    source = home / ".codex" / "skills" / "auto-skills"
    target = home / ".zcode" / "skills" / "auto-skills"
    for entry in (source, target):
        entry.parent.mkdir(parents=True)
    repo.rename(source)
    (source / ".git").mkdir()
    (source / ".git/HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    check("普通 Git 源码可在宿主目录中识别", wiz._installed_source(source))
    control = home / "worktree-control"
    (source / ".git").rename(control)
    (source / ".git").write_text("gitdir: " + str(control) + "\n", encoding="utf-8")
    doc = source / "SKILL.md"
    initial = (wiz._identity(source), wiz._identity(doc), doc.read_bytes())
    linked = _cli(source, env, "--link", "--mode", "link")
    update = _cli(source, env, "--deploy")
    check("宿主目录中的 Git worktree 跳过自身且能更新其他客户端",
          linked.returncode == update.returncode == 0 and target.samefile(source / ".dist/snapshot")
          and initial == (wiz._identity(source), wiz._identity(doc), doc.read_bytes()), update.stderr[-140:])
    before = _entry_manifest(wiz, home)
    refusal = _cli(source, env, "--link", "--agent", "codex")
    check("显式要求重写源码自身时拒绝且不修改其他入口",
          refusal.returncode == 1 and "源码目录" in refusal.stdout and _entry_manifest(wiz, home) == before)


def test_embedded_link(home):
    repo, env = _cli_fixture(home)
    host = home / ".zcode" / "skills"
    host.mkdir(parents=True)
    program = ("import sys; sys.path.insert(0, 'scripts'); "
               "old = (sys.stdout.encoding, sys.stdout.errors); import wizard_setup; "
               "result = wizard_setup.link_agents(mode='link', agent_names=['.zcode']); "
               "assert len(result['linked']) == 1 and old == (sys.stdout.encoding, sys.stdout.errors)")
    p = subprocess.run([sys.executable, "-B", "-c", program], cwd=repo, capture_output=True,
                       env=dict(env, PYTHONIOENCODING="ascii:strict"), timeout=45)
    entry = host / "auto-skills"
    check("嵌入 ASCII 宿主时已建立链接仍会返回成功，且不更改流配置",
          p.returncode == 0 and entry.is_dir() and entry.samefile(repo / ".dist" / "snapshot"),
          p.stderr.decode("ascii", "replace")[-150:])


def test_read_only_cli(home, *, has_yaml):
    """在不含初始配置的最小安装上真跑命令，检查整个临时目录没有新增或改写文件。"""
    repo, env = _cli_fixture(home)
    agent = home / ".zcode" / "skills" / "auto-skills"
    agent.mkdir(parents=True)
    (agent / "SKILL.md").write_bytes((repo / "SKILL.md").read_bytes())

    def files():
        return {path.relative_to(home): None if path.is_dir() else path.read_bytes()
                for path in home.rglob("*")}

    cases = [((), 0), (("--help",), 0), (("--status",), 0), (("--check-deploy",), 1),
             (("--dry-run",), 2), (("--mode", "copy"), 2), (("--deploy", "--link"), 2),
             (("--deploy", "--gf-mode", "true"), 2), (("--auto", "--dry-run"), 2),
             (("--link", "--agent", "skills"), 2), (("--link", "--agent", "../unknown"), 2),
             (("--link", "--agent", "zcode", "--agent", "typo"), 2),
             (("--link", "--agent", "zcode", "--agent", "codex"), 1),
             (("--agent", "zcode"), 2), (("--auto", "--agent", "zcode"), 2),
             (("--status", "--agent", "zcode"), 2), (("--deploy", "--agent", "zcode"), 2)]
    for operation in ("--connect-agents", "--link", "--unlink", "--deploy"):
        cases.append(((operation, "--dry-run"), 0))
    before = files()
    gbk = dict(env, PYTHONIOENCODING="gbk")
    probe = ("import sys; sys.path.insert(0, 'scripts'); "
             "old = (sys.stdout.encoding, sys.stderr.encoding); "
             "import config_manager; config_manager.deployment_write_scope(); import wizard_setup; "
             "assert (sys.stdout.encoding, sys.stderr.encoding) == old")
    imported = subprocess.run([sys.executable, "-B", "-c", probe], cwd=repo, env=gbk,
                              capture_output=True, timeout=30)
    check("配置模块加载向导不改调用方的输出编码", imported.returncode == 0 and files() == before)
    help_text = subprocess.run([sys.executable, "-B", "scripts/wizard_setup.py", "--help"],
                               cwd=repo, env=gbk, capture_output=True, timeout=30)
    check("向导的文本帮助遵从 PYTHONIOENCODING", help_text.returncode == 0
          and "部署" in help_text.stdout.decode("gbk", errors="replace") and files() == before)
    for args, expected in cases:
        command = (["-m", "scripts.wizard_setup"] if args == ("--status",) else ["scripts/wizard_setup.py"])
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", *command, *args],
                              cwd=repo, env=env, capture_output=True, timeout=30,
                              text=True, encoding="utf-8", errors="replace")
        if not has_yaml and args in ((), ("--status",), ("--connect-agents", "--dry-run")):
            check(f"缺 pyyaml 的 {' '.join(args) or '无参数'} 无副作用",
                  proc.returncode == 1 and "pyyaml" in proc.stderr and files() == before)
            continue
        ok = proc.returncode == expected and files() == before
        if expected == 0 and "--dry-run" in args:
            ok = ok and "[预演]" in proc.stdout
        check(f"冷安装只读或参数校验 {' '.join(args) or '无参数'}", ok,
              "" if ok else (proc.returncode, proc.stderr[-100:]))
    if not has_yaml:
        proc = _cli(repo, env, "--auto")
        check("缺 pyyaml 时冷安装不初始化", proc.returncode == 1 and "pyyaml" in proc.stderr and files() == before)
        skip("实时配置与冷安装坏配置保护", "缺 pyyaml，无法解析配置")
        return
    (repo / ".evolution").mkdir()
    settings = repo / ".evolution" / "config.yaml"
    settings.write_text("evolution_vault:\n  private_git_remote: https://fixture.invalid/private.git\n",
                        encoding="utf-8")
    before = files()
    status = subprocess.run([sys.executable, "-B", "-X", "utf8", "scripts/wizard_setup.py", "--status"],
                            cwd=repo, env=env, capture_output=True, timeout=30, text=True,
                            encoding="utf-8", errors="replace")
    check("状态可见但不会回显完整私有远端地址",
          status.returncode == 0 and "已绑定" in status.stdout and files() == before
          and "fixture.invalid" not in status.stdout + status.stderr)
    settings.write_text("persona: [private-test-marker]\n", encoding="utf-8")
    before = files()
    for args in (("--auto",), ("--status",), ("--connect-agents",), ("--connect-agents", "--dry-run")):
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", "scripts/wizard_setup.py", *args],
                              cwd=repo, env=env, capture_output=True, timeout=30,
                              text=True, encoding="utf-8", errors="replace")
        check(f"冷安装坏配置阻止 {' '.join(args)} 且不初始化",
              proc.returncode == 1 and files() == before and "配置结构错误" in proc.stderr
              and "private-test-marker" not in proc.stdout + proc.stderr and "Traceback" not in proc.stderr)


def test_deploy_boundaries(wiz, home):
    """确认入口只在明确指定的范围内切换，模拟复制/复核失败及恢复记录损坏。"""
    src = home / "src"
    src.mkdir()
    doc = src / "SKILL.md"
    doc.write_text("---\nname: auto-skills\n---\n", encoding="utf-8")
    roots = [(name, home / name / "skills") for name in "ABC"]
    for _, host in roots:
        host.mkdir(parents=True)
    a, b, c = [host / "auto-skills" for _, host in roots]
    with mock.patch.object(wiz, "SKILL_ROOT", src), mock.patch.object(wiz, "KNOWN_AGENT_PATHS", roots), \
            mock.patch.object(wiz.config_manager, "set_value", return_value=True), \
            mock.patch.object(wiz.config_manager, "get_value", return_value=[]), \
            mock.patch.object(wiz.config_manager, "update_value", _fake_update(wiz.config_manager)):
        def invoke(*args):
            with mock.patch.object(sys, "argv", ["wizard_setup.py", *args]):
                try:
                    return wiz.main()
                except SystemExit as exc:
                    return exc.code

        linked = wiz.link_agents(["A"], mode="link")
        snapshot = src / ".dist" / "snapshot"
        check("新装私有区缺失时可创建空目录和有效快照", not wiz.BUILD_DIST_WARNINGS
              and (src / ".evolution").is_dir() and not list((src / ".evolution").iterdir())
              and (snapshot / ".evolution").samefile(src / ".evolution"))
        check("冷安装成功建链且未扩大到其他宿主", linked["linked"] == ["A"]
              and a.samefile(snapshot) and not b.exists() and not c.exists())
        with mock.patch.object(wiz, "_copy_payload", side_effect=OSError("copy unavailable")):
            result = wiz.unlink_agents(["A"])
            check("副本失败不提前拆除可用入口", result["errors"] and a.samefile(snapshot))
        copied = wiz.link_agents(["A", "B"], mode="copy")
        check("仅复制模式保留链接并建立独立副本",
              copied["copied"] == ["B"] and a.samefile(snapshot) and not wiz._is_link(b))
        real_lstat = pathlib.Path.lstat

        def blocked(path, *args, **kwargs):
            if path == a:
                raise PermissionError("test")
            return real_lstat(path, *args, **kwargs)

        with mock.patch.object(pathlib.Path, "lstat", blocked):
            rows = wiz.check_deployment(False)
            check("入口不可读不影响其他入口巡检，不误报为未部署",
                  rows[0].get("inaccessible") == "PermissionError"
                  and [r["status"] for r in rows] == ["broken", "ok", "missing"])
            check("入口不可读时只读命令返回非零并提示检查权限",
                  invoke("--check-deploy") == 1 and invoke("--deploy", "--dry-run") == 1)
        other = home / "outside-root"
        other.mkdir()
        other_content = "---\nname: auto-skills\n---\nother"
        (other / "SKILL.md").write_text(other_content, encoding="utf-8")
        if a.is_symlink():
            a.unlink()
        else:
            a.rmdir()
        directory_link(a, other)
        check("仅复制模式不能删除错指链接",
              invoke("--deploy", "--mode", "copy") == 1 and a.samefile(other) and not c.exists())
        with mock.patch.object(wiz, "build_dist", wraps=wiz.build_dist) as build:
            code = invoke("--deploy")
        check("混合入口只重建一次快照，并且不会接入缺失根",
              code == 0 and build.call_count == 1 and a.samefile(snapshot) and not c.exists()
              and not wiz._is_link(b) and (other / "SKILL.md").read_text(encoding="utf-8") == other_content)
        unknown = c.parent / ".auto-skills.previous-unmanaged"
        unknown.mkdir()
        payload = unknown / "preserve.txt"
        payload.write_text("test", encoding="utf-8")
        meta = wiz._metadata(b)
        prior = meta.read_bytes()
        bad = wiz._record(b)
        bad["pending"] = {"token": "../unmanaged", "old": None, "new": wiz._identity(unknown), "kind": "copy"}
        meta.write_text(json.dumps(bad), encoding="utf-8")
        check("异常恢复记录不能触碰其他目录", invoke("--deploy") == 1 and
              payload.read_text(encoding="utf-8") == "test" and (b / "SKILL.md").exists())
        meta.write_bytes(prior)
        # 修改工程里的目录联接也不能破坏私有区，或把外部文件当成本包内容。
        sentinel = src / ".evolution" / "keep.txt"
        sentinel.write_text("private", encoding="utf-8")
        directory_link(src / "assets_link", src / ".evolution")
        check("重建快照不跟随源目录里的联接",
              wiz.build_dist() == snapshot and not wiz.BUILD_DIST_WARNINGS
              and not os.path.lexists(snapshot / "assets_link") and sentinel.is_file())


def test_vault_policy(wiz, home):
    """全新安装也能验证真实 Git 忽略规则。隔离库无远端，不读取任何用户数据。"""
    import private_sync_policy as policy
    import sync_evolution

    src = home / "repo"
    evo = src / ".evolution"
    evo.mkdir(parents=True)
    (src / "SKILL.md").write_text("fixture", encoding="utf-8")
    local = ("secrets/db.password", "secrets/notify_channels.json", "config.yaml",
             "memory/config.yaml", "obsidian_sync/config.json")
    runtime = ("db_spool/event", "db_health.json", "db_cleanup.json", "db_sync_errors.log",
               "archive/old", "hk-channel-state.json", ".ops.autoskills.guard",
               "journal/ops-probe.jsonl", "journal/local/ops-probe.jsonl",
               "knowledge/decisions/a.json", "knowledge/index.json", "knowledge/queue/probe")
    for rel in local + runtime:
        (evo / rel).parent.mkdir(parents=True, exist_ok=True)
        (evo / rel).write_text("{}", encoding="utf-8")
    linked, copied = home / "linked", home / "copied"
    linked.mkdir()
    copied.mkdir()
    roots = [("A", linked), ("B", copied)]
    with mock.patch.object(wiz, "SKILL_ROOT", src), mock.patch.object(wiz, "KNOWN_AGENT_PATHS", roots), \
            mock.patch.object(wiz.config_manager, "set_value", return_value=True), \
            mock.patch.object(wiz.config_manager, "update_value", _fake_update(wiz.config_manager)), \
            mock.patch.object(wiz.config_manager, "get_value", return_value=[]):
        result = wiz.link_agents(["A"], mode="link")
        check("测试入口确为可用链接", result["linked"] == ["A"], result["errors"])
        check("链接入口经私有层读取真源的同一凭据文件",
              (linked / "auto-skills" / ".evolution" / local[0]).samefile(evo / local[0]))
        check("实物副本不带私有层和凭据", wiz.connect_agents(["B"]) == ["B"]
              and not os.path.lexists(copied / "auto-skills" / ".evolution")
              and not any((host / "auto-skills" / rel).exists()
                          for _, host in roots for rel in wiz.SECRET_FILES))
        check("完整安装包含链接和副本两种形态",
              [row["status"] for row in wiz.check_deployment(False)] == ["linked", "ok"])

    scope = policy.Scope(memory=True, sync_approved=True, sync_handoffs=True)
    check("所有可选同步开启时仍拒绝凭据和本机配置",
          all(policy.path_reason(rel, scope) for rel in local + ("SeCreTs/db.password",)))
    check("私有库同步策略排除所有运行期状态",
          all(policy.path_reason(rel, scope) for rel in runtime))
    journal = "journal/v1/ops-probe.jsonl"
    check("操作日志只允许新版结构化文件并遵守同步开关",
          policy.path_reason(journal, scope) is None
          and policy.path_reason("journal/sync.log", scope)
          and policy.path_reason(journal, policy.Scope(sync_journal=False)))
    check("文档必须匹配完整路径",
          policy.path_reason("README.md", scope) is None and policy.path_reason("README.md.old", scope))

    env = policy.git_environment()
    env.pop("GIT_LITERAL_PATHSPECS", None)
    env.update(GIT_CONFIG_COUNT="0", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0")

    def git(*args):
        return subprocess.run(["git", *args], cwd=evo, env=env, timeout=30, check=True,
                              capture_output=True, text=True, encoding="utf-8").stdout.splitlines()

    git("init", "-q", "-b", "main")
    (evo / "README.md").write_text("test", encoding="utf-8")
    (evo / journal).parent.mkdir(parents=True, exist_ok=True)
    event = {"ts": "2026-12-01T12:30:45.000001", "event": "repo.push", "ok": True,
             "pushed": True, "commit": "abcdef1", "files": 1}
    (evo / journal).write_text(json.dumps(event) + "\n", encoding="utf-8")
    invalid = evo / "journal/v1/ops-extra.jsonl"
    invalid.write_text(json.dumps(dict(event, note="local text")) + "\n", encoding="utf-8")
    ignore = evo / ".gitignore"
    ignore.write_text("\n".join(sync_evolution.GITIGNORE_LINES) + "\n", encoding="utf-8")
    excluded = set(git("check-ignore", "--no-index", "--", *local, *runtime, "README.md", journal))
    check("Git 默认忽略本机配置、凭据、运行产物，并保留可同步文件",
          excluded == set(local + runtime), sorted(excluded))
    git("add", "--", "README.md", ".gitignore")
    staged = set(git("ls-files"))
    check("跟踪面可检查且完全符合白名单", staged == {"README.md", ".gitignore"}
          and not any(policy.path_reason(path, scope) for path in staged))
    ignore.unlink()
    plan = policy.inspect(evo, scope)
    check("忽略文件被移走后同步计划仍只放行合法日志",
          set(plan.selected) == {journal} and plan.excluded["local-private"] >= 2
          and plan.excluded["local-config"] >= 3, plan.report())
    check("忽略文件被移走时旧日志、本机明细及含附加正文的新版记录仍不能入库",
          all(plan.excluded[k] for k in ("legacy-journal", "local-journal", "journal-format")),
          plan.report())
    check("只读预览保留本机已有暂存内容", set(git("ls-files")) == staged)


def main():
    with tempfile.TemporaryDirectory(prefix="deploy-guards-") as tmp:
        keys = ("HOME", "USERPROFILE", "AUTO_SKILLS_STATS_DIR", "AUTO_SKILLS_DB_ISOLATE",
                "AUTO_SKILLS_REGISTRY_DIR", "AUTO_SKILLS_JOURNAL_DIR")
        env = dict.fromkeys(keys, tmp)
        env.update(AUTO_SKILLS_SYNC_DISABLE="1", GIT_CONFIG_NOSYSTEM="1",
                   GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_COUNT="0")
        with mock.patch.dict(os.environ, env):
            import config_manager
            config_manager.bind_skill_root(pathlib.Path(tmp), rebind_paths=True)
            return run_cases(pathlib.Path(tmp))


def run_cases(isolated):
    spec = importlib.util.spec_from_file_location("wiz", SCRIPT)
    wiz = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wiz)
    wiz.SKILL_ROOT = isolated
    (isolated / "SKILL.md").write_text("fixture", encoding="utf-8")

    # ---- 1. 链接形态跳过 ----
    names = [n for n, _ in wiz.KNOWN_AGENT_PATHS]
    check("KNOWN_AGENT_PATHS 含 Gemini CLI", any("Gemini" in n for n in names), names)

    check("KNOWN_AGENT_PATHS 含 ZCode", any(p.parent.name == ".zcode" for _, p in wiz.KNOWN_AGENT_PATHS))
    with tempfile.TemporaryDirectory() as tmp:
        test_snapshot(wiz, pathlib.Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_publish_recovery(wiz, pathlib.Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_legacy_upgrade(wiz, pathlib.Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_template_upgrade(wiz, pathlib.Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_unrelated_entry(wiz, pathlib.Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_reused_target(wiz, pathlib.Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_scope(wiz, pathlib.Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_safe_diagnostics(wiz, pathlib.Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_previous_purge(wiz, pathlib.Path(tmp))
        test_keep_snapshot(wiz, pathlib.Path(tmp) / "retention")
    with tempfile.TemporaryDirectory() as tmp:
        test_connect_without_base(wiz, pathlib.Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_setup_refresh(wiz, pathlib.Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_embedded_link(pathlib.Path(tmp))

    with tempfile.TemporaryDirectory() as tmp:
        home = pathlib.Path(tmp)
        # 造一个「链接形态」的根：target 是指向别处的 junction
        real = home / "real_snapshot"
        (real / "config").mkdir(parents=True)
        (real / "config" / "db.password").write_text("secret", encoding="utf-8")
        link_root = home / "linked_harness"
        link_root.mkdir()
        target = link_root / "auto-skills"
        directory_link(target, real)
        is_junction = wiz._is_junction(target) if os.name == "nt" else target.is_symlink()
        check("测试装置：目录链接建成功（否则本条不具判别力）", is_junction)
        if not is_junction:
            print("    跳过后续判据（非 Windows 或无 junction 权限）")
        else:
            # junction 里的凭据「看起来存在」
            check("经 junction 能看到凭据（正是会被误删的形态）",
                  (target / "config" / "db.password").exists())
            # 调 purge：必须跳过，不能删
            saved = wiz.KNOWN_AGENT_PATHS
            try:
                wiz.KNOWN_AGENT_PATHS = [("测试链接根", link_root)]
                removed = wiz.purge_deployed_secrets(verbose=False)
            finally:
                wiz.KNOWN_AGENT_PATHS = saved
            check("purge 对链接形态的根返回空（不移交任何删除）",
                  removed == [], removed)
            check("purge 后真源凭据仍在（没被顺着链接删掉）",
                  (real / "config" / "db.password").exists())

        # ---- 2. 副本形态必须被清（守卫不能变成永真）----
        copy_root = home / "copy_harness"
        (copy_root / "auto-skills" / "config").mkdir(parents=True)
        (copy_root / "auto-skills" / "SKILL.md").write_text(
            "---\nname: auto-skills\n---\n", encoding="utf-8")
        (copy_root / "auto-skills" / "config" / "db.password").write_text(
            "stale", encoding="utf-8")
        saved = wiz.KNOWN_AGENT_PATHS
        try:
            wiz.KNOWN_AGENT_PATHS = [("测试副本根", copy_root)]
            removed = wiz.purge_deployed_secrets(verbose=False)
        finally:
            wiz.KNOWN_AGENT_PATHS = saved
        check("purge 对副本形态仍会清（守卫没被改成永真）",
              len(removed) == 1, removed)
        check("清后副本里确实没了",
              not (copy_root / "auto-skills" / "config" / "db.password").exists())

    # ---- 3. check_deployment 的「含凭据」检测必须真的会报 ----
    #
    # 这一条补的是本文件 docstring 曾声称「已人工验证过」但**实际从未有效验证**
    # 的缺口：那次人工验证把探针放在了 <root>/skills/_guardtest/config/db.password，
    # 而守卫查的是 <root>/skills/auto-skills/config/db.password —— 路径对不上，
    # 守卫根本没被触发，得到的「OK」是无意义的。
    # 「校验器自己必须被负向测试打过」这条纪律在这里就是针对这种情况。
    with tempfile.TemporaryDirectory() as tmp:
        home = pathlib.Path(tmp)
        saved = wiz.KNOWN_AGENT_PATHS
        try:
            # 3a. 负向：副本形态 + 真凭据 → 必须报 leaked
            leak_root = home / "leak_harness"
            (leak_root / "auto-skills" / "config").mkdir(parents=True)
            (leak_root / "auto-skills" / "config" / "db.password").write_text(
                "leaked-secret", encoding="utf-8")
            wiz.KNOWN_AGENT_PATHS = [("测试副本根", leak_root)]
            rows = wiz.check_deployment(verbose=False)
            st = rows[0]["status"] if rows else "(无行)"
            check("副本形态含凭据 → 判为 leaked", st == "leaked", st)
            check("leaked 行里列出了具体文件",
                  "config/db.password" in (rows[0].get("leaked") or []),
                  rows[0].get("leaked") if rows else None)
            # 凭据残留优先级必须高于「内容不同步」：这个副本缺一大堆文件，
            # 若被降级成 stale，使用者就看不到「这里有真凭据」这句关键信息。
            check("leaked 优先级高于 stale（否则关键信息被淹没）",
                  st == "leaked")

            # 3b. 正向对照：同样的根但**没有**凭据 → 不能报 leaked
            #     （证明判据不是恒红；没有这一条，3a 通过也说明不了什么）
            clean_root = home / "clean_harness"
            (clean_root / "auto-skills" / "config").mkdir(parents=True)
            wiz.KNOWN_AGENT_PATHS = [("测试净副本根", clean_root)]
            rows2 = wiz.check_deployment(verbose=False)
            st2 = rows2[0]["status"] if rows2 else "(无行)"
            check("无凭据的副本不报 leaked（判据不是恒红）",
                  st2 != "leaked", st2)

            # 3c. 链接形态豁免：链接根下的凭据属于快照（设计使然），不能报 leaked
            snap = home / "snap_for_link"
            (snap / "config").mkdir(parents=True)
            (snap / "config" / "db.password").write_text("x", encoding="utf-8")
            (snap / "SKILL.md").write_text("# x", encoding="utf-8")
            linkroot = home / "link_harness"
            linkroot.mkdir()
            lt = linkroot / "auto-skills"
            directory_link(lt, snap)
            if wiz._is_junction(lt) or lt.is_symlink():
                wiz.KNOWN_AGENT_PATHS = [("测试链接根", linkroot)]
                rows3 = wiz.check_deployment(verbose=False)
                st3 = rows3[0]["status"] if rows3 else "(无行)"
                check("链接形态不报 leaked（凭据属快照是设计使然）",
                      st3 != "leaked", st3)
            else:
                skip("链接豁免判据", "junction 未建成")

            # 3d. 退出码：--check-deploy 见到 leaked 必须 exit 1
            #     否则守卫会「报出来但放过去」，等于没有门禁。
            wiz.KNOWN_AGENT_PATHS = [("测试副本根", leak_root)]
            saved_argv = sys.argv
            try:
                sys.argv = ["wizard_setup.py", "--check-deploy"]
                code = None
                try:
                    wiz.main()
                    code = 0
                except SystemExit as e:
                    code = e.code
            finally:
                sys.argv = saved_argv
            check("--check-deploy 见 leaked 退出码为 1", code == 1, "exit=%s" % code)
        finally:
            wiz.KNOWN_AGENT_PATHS = saved

    # ---- 4. 变异检查：把 leaked 计算废掉，3a 必须变红 ----
    with tempfile.TemporaryDirectory() as tmp:
        home = pathlib.Path(tmp)
        leak_root = home / "leak2"
        (leak_root / "auto-skills" / "config").mkdir(parents=True)
        (leak_root / "auto-skills" / "config" / "db.password").write_text(
            "s", encoding="utf-8")
        saved = wiz.KNOWN_AGENT_PATHS
        saved_secrets = wiz.SECRET_FILES
        try:
            wiz.KNOWN_AGENT_PATHS = [("测试副本根", leak_root)]
            wiz.SECRET_FILES = ()          # 变异：判据看不到任何凭据
            rows = wiz.check_deployment(verbose=False)
            st = rows[0]["status"] if rows else "(无行)"
            check("变异：清空 SECRET_FILES 后不再报 leaked（证明判据有效）",
                  st != "leaked", st)
        finally:
            wiz.SECRET_FILES = saved_secrets
            wiz.KNOWN_AGENT_PATHS = saved

    with tempfile.TemporaryDirectory() as tmp:
        test_vault_policy(wiz, pathlib.Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_read_only_cli(pathlib.Path(tmp), has_yaml=wiz.config_manager.yaml is not None)
    with tempfile.TemporaryDirectory() as tmp:
        test_agent_cli(wiz, pathlib.Path(tmp))
    for probe in (test_installed_cli, test_installed_source, test_record_drift,
                  test_copy_config_guard, test_wizard_script_paths):
        with tempfile.TemporaryDirectory() as tmp:
            probe(wiz, pathlib.Path(tmp))
    for shared in (True, False):
        with tempfile.TemporaryDirectory() as tmp:
            test_deploy_pair(wiz, pathlib.Path(tmp), shared=shared)
    with tempfile.TemporaryDirectory() as tmp:
        test_deploy_boundaries(wiz, pathlib.Path(tmp))

    ROOT = SCRIPT.parent.parent
    # ── 公开库：凭据路径必须在 .gitignore 里（结构不变式） ──
    # 不复刻提交钩子的内容扫描（那是另一套职责），这里只钉住"这些路径
    # 结构上不可能被提交"——这条没有任何其它地方覆盖。
    gi = ROOT / ".gitignore"
    if gi.exists():
        gtxt = gi.read_text(encoding="utf-8")
        must_ignore = [".evolution", "config/db.password",
                       "config/gateway.token", "config/gateway.url"]
        miss = [m for m in must_ignore if m not in gtxt]
        check("公开库 .gitignore 覆盖全部凭据路径", not miss, miss)
    else:
        # 缺 .gitignore 时上面那条判据会整条消失（擅自把「没检查」当「通过」）。
        # 公开库根必然有 .gitignore，缺失即仓库损坏，必须显式记失败。
        check("公开库 .gitignore 覆盖全部凭据路径", False, "找不到 %s" % gi)

    # ── 守卫：_is_junction 不能把非链接重解析点当 junction ──
    # 旧实现只判属性位 0x400：OneDrive 云端占位(0x9000xxxx) 也带这个位，于是正常目录
    # 被当成链接、部署时静默跳过（agy 第 42 轮实测 _is_junction(cloud)=True）。
    with tempfile.TemporaryDirectory() as tmp:
        _cd = pathlib.Path(tmp) / "_guard_cloud_tmp"
        _cd.mkdir()
        _ls_orig = os.lstat

        class _CloudStat:
            st_file_attributes = 0x410
            st_reparse_tag = 0x9000001A
            st_mode = 0o40755

        with mock.patch.object(os, "lstat", lambda p: _CloudStat() if str(p) == str(_cd) else _ls_orig(p)):
            _isj = wiz._is_junction(_cd)
        check("_is_junction 不把 OneDrive 云端占位当 junction", _isj is False, repr(_isj))

    with tempfile.TemporaryDirectory() as tmp:
        _t0 = pathlib.Path(tmp)
        _agent = _t0 / "agent"
        _agent.mkdir()
        _miss = _t0 / "miss"
        _miss.mkdir()
        _tgt = _agent / "auto-skills"
        directory_link(_tgt, _miss)
        _miss.rmdir()
        _snap = _t0 / "snap"
        _snap.mkdir()
        (_snap / "SKILL.md").write_text("# ok", encoding="utf-8")
        with mock.patch.object(wiz, "KNOWN_AGENT_PATHS", [("FakeAgent", _agent)]), \
                mock.patch.object(wiz, "build_dist", return_value=_snap):
            _res = wiz.link_agents()
        check("link_agents 悬空链接被重建为真链接（不假报 copied）",
              "FakeAgent" in (_res.get("linked") or []) and not (_res.get("copied") or [])
              and _tgt.samefile(_snap), _res)

    print()
    total = len(PASS) + len(FAIL)
    _state = "HAS_FAIL" if FAIL else ("PARTIAL" if SKIPS else "ALL_PASS")
    print("RESULT: %s (%d/%d%s)"
          % (_state, len(PASS), total,
             (", %d skip" % len(SKIPS)) if SKIPS else ""))
    if SKIPS:
        # 未执行的判据既不算通过、也不能被 ALL_PASS 掩盖（agy 第 38 轮 C1 的同一缺陷模式）。
        # 门禁只看退出码：只换文案仍返回 0。3 = 有判据未执行（区别于 1 = 有判据失败）。
        if "--allow-skip" in sys.argv:
            print("[WARN] %d 项判据未执行（--allow-skip 放行，不构成通过）" % len(SKIPS))
            return 1 if FAIL else 0
        for _tag, _why in SKIPS:
            print("  NOT RUN: %s —— %s" % (_tag, _why))
        print("NOT PASS: %d 项判据未执行，不计入通过"
              "（请按前文提示补齐依赖或确认链接支持后复测）" % len(SKIPS))
        return 1 if FAIL else 3
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
