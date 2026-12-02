#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
_test_agent_memory.py — 私有记忆层（scripts/agent_memory.py）回归

判据只对准「别人会因此做错事」的地方：

1. 落点解析：默认在 .evolution/memory，环境变量能把它挪走（测试必须完全隔离，
   否则每跑一次就往真实记忆里灌假条目）。
2. 骨架幂等：init 两次，第二次不该"新建"任何东西。
3. 条目格式与 DSH 一致：`[id:xxxxxxxx] [YYYY-MM-DD] 正文`，非空文件先补 `§`。
4. 每日日志：一天一个文件、带日期标题、`- [HH:MM]` 追加。
5. 项目作用域：路径 -> id 走绑定；未绑定时派生 id 必须稳定（同路径两次相同）。
6. 导入白名单：只收记忆形状的文件；prompts.json / .git / 其它状态文件绝不进来。
   已存在的空占位不能被 mtime 挡住（首次导入的真坑）。
7. 导入幂等：第二次全跳过；源更新才覆盖，覆盖前留档。
8. 导出：写回后目标内容与私有层一致。
9. 同步开关：默认 False；写着 true 才为 True（默认必须是关，否则记忆会悄悄进库）。
10. 真实记忆层未被测试污染。
11. 推送前快照（pull_from_dsh）：journal 可关（关闭时一条都不写，否则 git add 前就有改动、
    并发后到者每轮凭空产一个噪音提交）；内容相同即使 mtime 更新也跳过；AGENTS.md 取
    DSH 那份（~/.dsh/AGENTS.md），没有时才退回 Codex。

运行：python scripts/_test_agent_memory.py
"""

import os
import shutil
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# 日志也要隔离：agent_memory 会记 memory 事件，跑到真实日志里就是污染
try:
    from _test_isolation import isolate_journal
except Exception:  # pragma: no cover
    def isolate_journal(_tag):
        return None

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(("  [PASS] " if cond else "  [FAIL] ") + name + (f"  <- {detail}" if detail and not cond else ""))


def main() -> int:
    isolate_journal("agent-memory")
    real_dir = SCRIPT_DIR.parent / ".evolution" / "memory"
    real_before = sorted(p.name for p in real_dir.iterdir()) if real_dir.is_dir() else None
    # 留档落点也必须跟着隔离走：曾经写死 SKILL_ROOT，跑一次回归就往真实 archive/ 灌一个
    # memory-import-* 目录（实测攒到 26 个）。
    real_archive = SCRIPT_DIR.parent / ".evolution" / "archive"
    arch_before = sorted(p.name for p in real_archive.glob("memory-import-*")) if real_archive.is_dir() else []

    tmp = Path(tempfile.mkdtemp(prefix="agent-memory-test-"))
    fake_dsh = tmp / "dsh-memories"
    (fake_dsh / "daily").mkdir(parents=True)
    (fake_dsh / "projects" / "abc123abc123").mkdir(parents=True)
    (fake_dsh / "prompts.json").write_text("9.9MB 不该进来", encoding="utf-8")
    (fake_dsh / "plugin-state.json").write_text("{}", encoding="utf-8")
    (fake_dsh / ".git").mkdir()
    (fake_dsh / ".git" / "HEAD").write_text("ref: refs/heads/main", encoding="utf-8")
    (fake_dsh / "MEMORY.md").write_text(
        "[id:aaaa1111] [2026-01-01] 全局记忆一条\n§\n", encoding="utf-8")
    (fake_dsh / "USER.md").write_text("[id:bbbb2222] [2026-01-01] 用户偏好一条\n§\n", encoding="utf-8")
    (fake_dsh / "daily" / "2026-01-01.md").write_text("# 2026-01-01\n\n- [10:00] 每日一条\n", encoding="utf-8")
    (fake_dsh / "projects" / "abc123abc123" / "KEY.md").write_text("项目关键记忆\n", encoding="utf-8")
    (fake_dsh / "projects" / "abc123abc123" / "MEMORY.md").write_text("项目记忆\n", encoding="utf-8")

    mem = tmp / "memory"
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(mem)
    os.environ["AUTO_SKILLS_DSH_MEMORIES"] = str(fake_dsh)
    os.environ["AUTO_SKILLS_CODEX_AGENTS"] = str(fake_dsh / "AGENTS.md")
    (fake_dsh / "AGENTS.md").write_text("# 共享规则\n规则正文\n", encoding="utf-8")

    for mod in ("agent_memory",):
        sys.modules.pop(mod, None)
    import agent_memory as am

    print("[1] 落点解析")
    check("环境变量优先", am.memory_dir() == mem.resolve(), str(am.memory_dir()))
    check("DSH 目录按环境变量", am.dsh_memories() == fake_dsh.resolve(), str(am.dsh_memories()))

    print("[2] 骨架幂等")
    created1 = am.ensure_layout()
    check("首次建出骨架", {"daily/", "projects/", "config.yaml", "MEMORY.md"} <= set(created1), str(created1))
    created2 = am.ensure_layout()
    check("第二次不新建", created2 == [], str(created2))
    check("归档轨有表头", "归档轨" in (mem / "MEMORY-archive.md").read_text(encoding="utf-8"))

    print("[3] 条目格式")
    ok = am.append_entry(mem / "MEMORY.md", "第一条测试记忆")
    body = (mem / "MEMORY.md").read_text(encoding="utf-8")
    check("写入成功", ok)
    check("带 id 与日期前缀", "[id:" in body and datetime.now().strftime("%Y-%m-%d") in body)
    check("以 § 收尾", body.rstrip().endswith("§"))
    before = body
    am.append_entry(mem / "MEMORY.md", "第二条测试记忆")
    after = (mem / "MEMORY.md").read_text(encoding="utf-8")
    check("两条之间只有一个 § 分隔", after.count("§") == 2 and before.count("§") == 1, f"{before.count('§')}->{after.count('§')}")
    check("空文本不落盘", am.append_entry(mem / "MEMORY.md", "   ") is False)

    print("[4] 每日日志")
    ok, dpath = am.append_daily("每日日志测试")
    dtext = dpath.read_text(encoding="utf-8")
    check("文件名是今天", dpath.name == datetime.now().strftime("%Y-%m-%d") + ".md", dpath.name)
    check("有日期标题", dtext.startswith("# " + datetime.now().strftime("%Y-%m-%d")))
    check("是 - [HH:MM] 形状", "- [" in dtext and "] 每日日志测试" in dtext)

    print("[5] 项目作用域")
    derived_a = am.derive_id(r"D:\some\project")
    derived_b = am.derive_id(r"d:/some/project/")
    check("派生 id 稳定（大小写/尾斜杠无关）", derived_a == derived_b, f"{derived_a} vs {derived_b}")
    pid, why = am.resolve_project(r"D:\bound\project")
    check("未绑定用派生 id", pid == am.derive_id(r"D:\bound\project"), why)
    am.load_index  # 存在性
    data = am.load_index()
    data.setdefault("projects", {})["deadbeefcafe"] = {"path": r"D:\bound\project"}
    am.save_index(data)
    pid2, why2 = am.resolve_project(r"D:\bound\project")
    check("绑定后按绑定解析", pid2 == "deadbeefcafe", why2)

    print("[6] 导入白名单与空占位")
    stats = am.import_from(fake_dsh)
    check("导入 4 个记忆文件", stats["copied"] == 4, str(stats))
    # USER.md 仍是 init 建的空占位（第 3 步只写过 MEMORY.md），它必须被真实内容填上：
    # 这是「空文件 mtime 比源新 → 永久挡住首次导入」那个坑的判据。
    check("空占位被真实内容替换", "用户偏好一条" in (mem / "USER.md").read_text(encoding="utf-8"))
    check("prompts.json 没进来", not (mem / "prompts.json").exists())
    check("plugin-state.json 没进来", not (mem / "plugin-state.json").exists())
    check(".git 没进来", not (mem / ".git").exists())
    check("daily 进来了", (mem / "daily" / "2026-01-01.md").is_file())
    check("项目 KEY 进来了", (mem / "projects" / "abc123abc123" / "KEY.md").is_file())

    print("[7] 导入幂等与覆盖留档")
    stats2 = am.import_from(fake_dsh)
    check("第二次全跳过", stats2["copied"] == 0, str(stats2))
    time.sleep(0.01)
    (fake_dsh / "USER.md").write_text("[id:cccc3333] [2026-02-02] 更新后的用户偏好\n§\n", encoding="utf-8")
    os.utime(fake_dsh / "USER.md", None)
    stats3 = am.import_from(fake_dsh)
    check("源更新后覆盖 1 个", stats3["copied"] == 1, str(stats3))
    check("覆盖后内容为新", "更新后的用户偏好" in (mem / "USER.md").read_text(encoding="utf-8"))
    # 留档必须落在**隔离的**记忆层旁边（mem.parent/archive），而不是真实 .evolution/archive：
    # 判据要盯着新落点本身，用真实目录 glob 等于没验证（那条断言会永远真或永远假）。
    iso_arch = mem.parent / "archive"
    check("覆盖前留档落在隔离目录", bool(list(iso_arch.glob("memory-import-*/USER.md"))),
          str([str(p.relative_to(mem.parent)) for p in iso_arch.glob("*")][:3]))

    print("[8] 导出")
    os.environ["AUTO_SKILLS_DSH_MEMORIES"] = str(fake_dsh)
    export_dst = tmp / "export-target"
    for name in ("MEMORY.md",):
        (export_dst / name).parent.mkdir(parents=True, exist_ok=True)
    stats4 = am.export_to(export_dst)
    check("导出写到了目标", (export_dst / "MEMORY.md").is_file() and stats4["copied"] >= 1, str(stats4))
    check("内容与私有层一致",
          (export_dst / "MEMORY.md").read_text(encoding="utf-8") == (mem / "MEMORY.md").read_text(encoding="utf-8"))

    print("[9] 同步开关")
    check("默认关闭", am.sync_enabled() is False, str(am.read_config().get("sync.enabled")))
    am.set_config("sync.enabled", "true")
    check("置 true 后为真", am.sync_enabled() is True)
    am.set_config("sync.enabled", "false")
    check("置 false 后为假", am.sync_enabled() is False)
    cfg_text = (mem / "config.yaml").read_text(encoding="utf-8")
    check("改开关保留注释", "唯一开关" in cfg_text or "跨端同步" in cfg_text)

    print("[10] 真实记忆层未被污染")
    real_after = sorted(p.name for p in real_dir.iterdir()) if real_dir.is_dir() else None
    check("真实记忆层目录未变", real_before == real_after, f"{real_before} -> {real_after}")
    arch_after = sorted(p.name for p in real_archive.glob("memory-import-*")) if real_archive.is_dir() else []
    check("隔离跑回归不往真实 archive/ 灌备份", arch_before == arch_after,
          f"{len(arch_before)} -> {len(arch_after)}")

    print("[11] 推送前快照（pull_from_dsh）")
    # 这一段守的是「调用即推送」那条链路：sync_private_evolution 在 git add -A 之前
    # 调它，把 DSH 的九类记忆快照进私有层。三个判据各有具体事故对应：
    #   ① 里面写 journal → add 之前就有改动 → did_work 判空失效、并发后到者每轮
    #      凭空产一个纯噪音提交（已实测过 12 个提交的场面）；
    #   ② 只看 mtime → DSH 每轮重写当天日志，内容没变也算改动，同样制造提交；
    #   ③ AGENTS.md 取错来源 → 推上去的是 codex 那份，用户点名的全局规则没上云。
    (fake_dsh / "projects" / "abc123abc123" / "KEY-archive.md").write_text(
        "项目关键记忆归档\n", encoding="utf-8")
    dsh_agents = tmp / "dsh-AGENTS.md"
    dsh_agents.write_text("# DSH 全局规则\n只允许这一行\n", encoding="utf-8")
    os.environ["AUTO_SKILLS_DSH_AGENTS"] = str(dsh_agents)

    journal_calls = []
    _orig_journal = am.journal_record
    am.journal_record = lambda *a, **k: journal_calls.append((a, k))
    try:
        pulled = am.pull_from_dsh(journal=False)
    finally:
        am.journal_record = _orig_journal
    check("快照把新文件带进来", pulled["copied"] >= 1, str(pulled))
    check("journal=False 一条日志都不写", journal_calls == [], str(journal_calls))
    check("九类落点齐全",
          all((mem / p).is_file() for p in (
              "MEMORY.md", "USER.md", "MEMORY-archive.md", "USER-archive.md",
              "AGENTS.md", "daily/2026-01-01.md",
              "projects/abc123abc123/MEMORY.md", "projects/abc123abc123/KEY.md",
              "projects/abc123abc123/KEY-archive.md")),
          str(sorted(p.name for p in mem.iterdir())))
    check("AGENTS.md 取 DSH 那份",
          "DSH 全局规则" in (mem / "AGENTS.md").read_text(encoding="utf-8"),
          (mem / "AGENTS.md").read_text(encoding="utf-8")[:40])
    check("规则也算进快照结果", pulled["agents_md"] == "copied", str(pulled))

    # 内容不变、只把 mtime 调新：必须仍然跳过（DSH 每轮重写当天日志，这是常态）。
    # 探针用 USER.md：它两侧此刻内容一致（上面刚由 import 写入）。
    # 不能拿 MEMORY.md 当探针——[3] 往私有层追加过条目，两侧本来就有真实差异，
    # 那种情况**就该**覆盖（否则本地新写的记忆永远上不去）。
    user_text = (fake_dsh / "USER.md").read_text(encoding="utf-8")
    (fake_dsh / "USER.md").write_text(user_text, encoding="utf-8")
    future = time.time() + 30
    os.utime(fake_dsh / "USER.md", (future, future))
    pulled2 = am.pull_from_dsh(journal=False)
    check("内容相同即使 mtime 更新也跳过", pulled2["copied"] == 0, str(pulled2))

    journal_calls2 = []
    am.journal_record = lambda *a, **k: journal_calls2.append((a, k))
    try:
        am.import_from(fake_dsh, journal=True)
    finally:
        am.journal_record = _orig_journal
    check("journal=True 时仍写一条（显式导入要留痕）", len(journal_calls2) == 1, str(journal_calls2))

    # ---- 空来源守卫：DSH 侧被重置/写坏成 0 字节时不得清空已同步的私有层 --------
    # 真实危害路径：DSH 升级或重建 memories 会把文件写空，快照照着复制 => 私有层被清空
    # 并提交推送；`archive/` 留档不进版本库（私有库 .gitignore 排除），救不回远端。
    print("\n[空来源守卫]")
    victim = mem / "MEMORY.md"
    before20 = victim.read_text(encoding="utf-8")
    check("前置：私有层 MEMORY.md 确实有内容", bool(before20.strip()), repr(before20[:40]))
    (fake_dsh / "MEMORY.md").write_text("", encoding="utf-8")
    future20 = time.time() + 60
    os.utime(fake_dsh / "MEMORY.md", (future20, future20))   # 就算源更新也不许清空
    st20 = am.import_from(fake_dsh, journal=False)
    check("空来源被跳过（copied=0）", st20["copied"] == 0, str(st20))
    check("私有层内容一个字节都没动",
          victim.read_text(encoding="utf-8") == before20, None)
    am.import_from(fake_dsh, force=True, journal=False)
    check("--force 仍是逃生口（显式清空能生效）",
          victim.read_text(encoding="utf-8") == "", repr(victim.read_text(encoding="utf-8")[:20]))

    # ---- 计数诚实性：写失败不得计入「写入」 ------------------------------------
    # 汇总行是「快照到底生效没有」的唯一凭据；把失败算成写入等于自证成功。
    print("\n[计数诚实性]")
    m21 = tmp / "mem-failcheck"
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(m21)
    am.ensure_layout()
    (m21 / "MEMORY.md").unlink()
    (m21 / "MEMORY.md").mkdir()          # 目标路径是目录 -> 写入必然失败
    src21 = tmp / "dsh-failcheck"
    src21.mkdir(parents=True, exist_ok=True)
    (src21 / "MEMORY.md").write_text("new\n", encoding="utf-8")
    st21 = am.import_from(src21, force=True, journal=False)
    check("写入失败不计入 copied", st21.get("copied") == 0, str(st21))
    check("写入失败单独计入 failed", st21.get("failed") == 1, str(st21))
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(mem)

    # ---- CLI 退出码与事实一致（写失败必须非零；幂等跳过不是失败） -------------
    print("\n[CLI 退出码]")
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(m21)   # m21 的 MEMORY.md 是目录 -> 写必失败
    rc_imp = am.main(["import", "--from", str(src21), "--force"])
    check("import 写失败时退出码非零", rc_imp == 1, rc_imp)
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(mem)
    dst22 = tmp / "export-twice"
    dst22.mkdir(parents=True, exist_ok=True)
    am.export_to(dst22, force=True)
    rc_exp = am.main(["export", "--to", str(dst22)])
    # 早先 `skipped>0 → 1`：导出的「跳过」是幂等的正常结果，却被判成失败，
    # 于是「再导一次」永远非零；而真正写失败（failed>0）反而返回 0。
    check("export 第二次全跳过仍返回 0（幂等不是失败）", rc_exp == 0, rc_exp)

    # ---- 口径与逃生口补测（独立复查列的覆盖缺口）-----------------------------
    print("\n[口径补测]")
    import contextlib
    import io

    # 1) journal 的 ok 必须跟着 failed 走：全失败还记 ok=True 等于账本自证成功。
    calls_j = []
    orig_j = am.journal_record
    am.journal_record = lambda *a, **k: calls_j.append((a, k))
    try:
        os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(m21)
        am.import_from(src21, force=True, journal=True)
    finally:
        am.journal_record = orig_j
        os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(mem)
    check("写失败时 journal 记 ok=False 且带 failed",
          bool(calls_j) and calls_j[0][1].get("ok") is False
          and calls_j[0][1].get("failed") == 1, calls_j[:1])

    # 2) --dry-run 报「将写入 N」：早先 dry 模式不计数，汇总恒为「写入 0」。
    src_dry = tmp / "dsh-dry"
    src_dry.mkdir(parents=True, exist_ok=True)
    (src_dry / "USER.md").write_text("dry-run 专用内容\n", encoding="utf-8")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        st_dry = am.import_from(src_dry, dry=True, journal=False)
    out_dry = buf.getvalue()
    check("dry-run 单独计数并说明「将写入」",
          st_dry.get("planned", 0) >= 1 and "将写入" in out_dry
          and st_dry.get("copied") == 0, (st_dry, out_dry[-70:]))

    # 3) import-agents 的 --force 是逃生口：不带 force 时被空来源守卫拦住。
    agents_src = tmp / "agents-empty.md"
    agents_src.write_text("", encoding="utf-8")
    target_agents = mem / "AGENTS.md"
    before_agents = target_agents.read_text(encoding="utf-8")
    os.environ["AUTO_SKILLS_DSH_AGENTS"] = str(agents_src)
    try:
        r_guard = am.import_agents_md()
        check("AGENTS.md 空来源被守卫拦住、内容保留",
              r_guard == "skipped"
              and target_agents.read_text(encoding="utf-8") == before_agents,
              (r_guard, target_agents.read_text(encoding="utf-8")[:20]))
        r_force = am.import_agents_md(force=True)
        check("import-agents 的 --force 是逃生口（确实清空了那份）",
              r_force == "copied" and target_agents.read_text(encoding="utf-8") == "",
              (r_force, target_agents.read_text(encoding="utf-8")[:20]))
    finally:
        os.environ.pop("AUTO_SKILLS_DSH_AGENTS", None)
        target_agents.write_text(before_agents, encoding="utf-8")

    # 4) export 的空来源守卫：私有层那份为空，不得抹掉目标侧内容。
    dst_guard = tmp / "export-guard"
    dst_guard.mkdir(parents=True, exist_ok=True)
    (dst_guard / "MEMORY.md").write_text("目标侧重要内容\n", encoding="utf-8")
    empty_mem = tmp / "mem-empty"
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(empty_mem)
    am.ensure_layout()
    (empty_mem / "MEMORY.md").write_text("", encoding="utf-8")
    st_guard = am.export_to(dst_guard, force=False)
    check("export 空来源被跳过、目标内容未变",
          (dst_guard / "MEMORY.md").read_text(encoding="utf-8") == "目标侧重要内容\n"
          and st_guard.get("skipped", 0) >= 1, st_guard)
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(mem)

    # ---- 五轨能力：分支感知 / 分层注入 / 归档与删除（精确匹配） ----------------
    print("\n[五轨：分支 / 注入 / 归档]")
    proj_dir = tmp / "proj-five-track"
    proj_dir.mkdir(parents=True, exist_ok=True)
    pid5, _how5 = am.resolve_project(str(proj_dir))
    pdir5 = mem / "projects" / pid5
    pdir5.mkdir(parents=True, exist_ok=True)
    # 反向对照：解析结果必须是 12 位十六进制 id，且落点在记忆层内——此前把
    # 「未绑定的绝对路径」当成项目 id，`root/"projects"/<abs>` 会替换掉基路径，
    # 于是 KEY.md 被写进了项目目录（端到端实测踩到，当时的测试跟着错一起绿）。
    _hex5 = len(pid5) == 12 and all(c in "0123456789abcdef" for c in pid5)
    check("未绑定的绝对路径不会被当成项目 id（派生 12 位十六进制）", _hex5, pid5)
    check("项目记忆落在记忆层内、没有写进项目目录",
          str(pdir5.resolve()).startswith(str(mem.resolve()))
          and not (proj_dir / "KEY.md").exists() and not (proj_dir / "MEMORY.md").exists(),
          (str(pdir5), sorted(x.name for x in proj_dir.iterdir())))
    key5 = pdir5 / "KEY.md"
    key5.write_text("", encoding="utf-8")
    am.append_entry(key5, "所有分支都适用的约定", branch="")
    am.append_entry(key5, "只在 dev 上生效的约定", branch="dev")
    e_all, e_dev = am.read_entries("key", str(proj_dir))[0], am.read_entries("key", str(proj_dir))[1]
    check("带分支写入的条目含 [git dev] 标记", "[git dev]" in e_dev, e_dev[:40])
    check("无标记条目 entry_branch 为空", am.entry_branch(e_all) == "", am.entry_branch(e_all))
    check("无标记条目对所有分支可见",
          am.entry_visible(e_all, "main") and am.entry_visible(e_all, ""), None)
    check("dev 标记在 main 上不可见", not am.entry_visible(e_dev, "main"), None)
    check("dev 标记在 dev 上可见", am.entry_visible(e_dev, "dev"), None)
    check("分支未知时只给无标记（dev 条目不可见）", not am.entry_visible(e_dev, ""), None)

    # 注入只取三轨；key 按分支过滤；预算裁掉多余条目并标记 truncated
    mem5 = mem / "MEMORY.md"
    mem5.write_text("", encoding="utf-8")
    am.append_entry(mem5, "长期事实甲")
    am.append_entry(mem5, "长期事实乙")
    data5 = am.inject_build(str(proj_dir), "dev", 10 ** 6)
    scopes5 = [s["scope"] for s in data5["sections"]]
    check("注入只含 user/memory/key 三轨", scopes5 == ["user", "memory", "key"], scopes5)
    check("注入文本含三轨标题", all(t in data5["text"] for t in ("用户档案", "长期记忆", "项目关键记忆")), None)
    check("daily/project 两轨不进注入", "daily/" not in data5["text"] and "项目日志" not in data5["text"], None)
    dev_entries5 = data5["sections"][2]["entries"]
    check("dev 分支注入含 dev 条目（共 2 条）", len(dev_entries5) == 2, len(dev_entries5))
    data5m = am.inject_build(str(proj_dir), "main", 10 ** 6)
    check("main 分支注入不含 dev 条目（共 1 条）", len(data5m["sections"][2]["entries"]) == 1,
          len(data5m["sections"][2]["entries"]))
    data5s = am.inject_build(str(proj_dir), "dev", 10)
    check("预算 10 字符连一条都放不下 -> truncated 且 used==0",
          data5s["truncated"] is True and data5s["used"] == 0,
          (data5s["truncated"], data5s["used"]))

    # 归档：按完整正文精确匹配；包含关系不得误删；归档轨带说明头
    am.append_entry(mem5, "短条目 B")
    long5 = "长条目 A（正文里包含「短条目 B」这几个字，用来验证不是子串匹配）"
    am.append_entry(mem5, long5)
    before5 = am.read_entries("memory")
    res5 = am.archive_entry("memory", before5[2])   # 短条目 B（第三条）
    check("归档返回 ok", res5.get("ok") is True, res5)
    after5 = am.read_entries("memory")
    check("被归档的那条已不在主轨", before5[2] not in after5, len(after5))
    check("长条目 A 仍在主轨（没有被子串匹配误删）", long5 in "\n".join(after5), len(after5))
    arc5 = mem / "MEMORY-archive.md"
    check("归档轨写入且保留说明头",
          arc5.is_file() and arc5.read_text(encoding="utf-8").lstrip().startswith("<!--")
          and before5[2] in am.read_entries("archive-memory"), None)
    bad5 = am.archive_entry("memory", "长条目 A")
    check("非完整正文（含关系片段）不匹配 -> 拒绝", bad5.get("ok") is False, bad5)

    # 删除：按 id 精确删一条，不动同文件其它条目
    target5 = am.read_entries("memory")[0]
    tid5 = am.entry_id(target5)
    del5 = am.delete_entry("memory", tid5)
    check("按 id 删除成功", del5.get("ok") is True and target5 not in am.read_entries("memory"),
          (del5, len(am.read_entries("memory"))))
    check("未命中的 id 删除被拒绝", am.delete_entry("memory", "deadbeef").get("ok") is False, None)

    # ---- 五轨加固：CLI 路径 / 预算顺序 / key 归档 / 越界 / 墓碑（独立复查列的假绿缺口）
    print("\n[五轨加固]")
    # ① daily 的分支标记（显式与自动两条路）
    okD, pD = am.append_daily("显式分支日志", branch="dev")
    lastD = [l for l in pD.read_text(encoding="utf-8").splitlines() if "显式分支日志" in l]
    check("append_daily 显式分支写入 [git dev]", okD and lastD and "[git dev]" in lastD[0], lastD[:1])
    _orig_br = am._current_branch
    am._current_branch = lambda cwd=None: "auto-br"
    try:
        okD2, pD2 = am.append_daily("自动探测分支日志", branch=None)
    finally:
        am._current_branch = _orig_br
    lastD2 = [l for l in pD2.read_text(encoding="utf-8").splitlines() if "自动探测分支日志" in l]
    check("append_daily 不传分支时自动带上探测到的分支",
          okD2 and lastD2 and "[git auto-br]" in lastD2[0], lastD2[:1])

    # ② 预算必须「最新优先」：构造只装得下最新一条的预算，正序实现会选到最旧
    mem5.write_text("", encoding="utf-8")
    am.append_entry(mem5, "最旧条目AAAA")
    am.append_entry(mem5, "中间条目BBBB")
    am.append_entry(mem5, "最新条目CCCC")
    e_new5 = am.read_entries("memory")[-1]
    _user_bak5 = (mem / "USER.md").read_text(encoding="utf-8")
    (mem / "USER.md").write_text("", encoding="utf-8")   # 三轨共享预算，先让 user 轨为空
    data_ord = am.inject_build(str(proj_dir), "dev", len(e_new5) + 2)
    (mem / "USER.md").write_text(_user_bak5, encoding="utf-8")
    picked_ord = data_ord["sections"][1]["entries"]
    check("预算只够一条时保留最新那条（不是最旧）",
          picked_ord == [e_new5] and data_ord["truncated"] is True, (picked_ord, data_ord["truncated"]))

    # ③ key 作用域归档：落 KEY-archive.md 并保留说明头
    key5.write_text("", encoding="utf-8")
    am.append_entry(key5, "通用约定K")
    am.append_entry(key5, "dev 约定K", branch="dev")
    kdev = [e for e in am.read_entries("key", str(proj_dir)) if "dev 约定K" in e][0]
    resK = am.archive_entry("key", am.entry_id(kdev), str(proj_dir))
    karc = pdir5 / "KEY-archive.md"
    check("key 归档落 KEY-archive.md 且保留说明头",
          resK.get("ok") is True and karc.is_file()
          and karc.read_text(encoding="utf-8").lstrip().startswith("<!--")
          and "dev 约定K" not in "\n".join(am.read_entries("key", str(proj_dir))),
          (resK, karc.exists()))

    # ④ 归档轨写失败时主轨必须原样保留
    am.append_entry(pdir5 / "MEMORY.md", "项目日志条目P")
    (pdir5 / "MEMORY-archive.md").mkdir(exist_ok=True)
    resFail = am.archive_entry("project", am.entry_id(am.read_entries("project", str(proj_dir))[0]),
                               str(proj_dir))
    stillP = any("项目日志条目P" in e for e in am.read_entries("project", str(proj_dir)))
    check("归档轨不可写时返回失败且主轨不丢条目", resFail.get("ok") is False and stillP, resFail)

    # ⑤ CLI 路径与退出码（不经过 Python 函数直调）
    check("CLI inject --json 退出码 0", am.main(["inject", "--project", str(proj_dir), "--json"]) == 0, None)
    check("CLI archive 未命中退出码 1", am.main(["archive", "memory", "deadbeef"]) == 1, None)
    check("CLI delete daily 被拒绝（防清空整日日志）", am.main(["delete", "daily", "x"]) == 1, None)
    rcApp = am.main(["append", "daily", "--text", "CLI 写日志", "--branch", "cli-br"])
    lastCli = [l for l in pD2.read_text(encoding="utf-8").splitlines() if "CLI 写日志" in l]
    check("CLI append daily --branch 生效", rcApp == 0 and lastCli and "[git cli-br]" in lastCli[0], lastCli[:1])

    # ⑥ `--project ..` 不得越界（曾把 KEY.md/MEMORY.md 写进记忆根/全局轨）
    _proj_root5 = (mem / "projects").resolve()
    _sf_dot = am.scope_file("project", "..")
    _sf_dot2 = am.scope_file("key", ".")
    def _inside_projects5(p):
        if p is None:
            return True
        try:
            rp = Path(p).resolve()
        except OSError:
            return False
        # `is_relative_to` 而不是 startswith：`projects-evil/...` 能骗过前缀判断
        return rp != _proj_root5 and rp.is_relative_to(_proj_root5)

    check("`--project ..` 的落点不出 projects/（或直接拒绝）",
          _inside_projects5(_sf_dot) and _inside_projects5(_sf_dot2),
          (str(_sf_dot), str(_sf_dot2)))
    check("resolve_project('..') 不把 '..' 当 id", am.resolve_project("..")[0] != "..", am.resolve_project("..")[0])
    _global_before5 = (mem / "MEMORY.md").read_text(encoding="utf-8")
    am.main(["append", "project", "--project", "..", "--text", "越界探针"])
    check("CLI `append project --project ..` 后全局 MEMORY.md 未被改写",
          (mem / "MEMORY.md").read_text(encoding="utf-8") == _global_before5, None)

    # ⑦ bind --id 后按 id 解析到 projects/<id>
    rcBind = am.main(["bind", str(proj_dir), "--id", "customid5"])
    sf = am.scope_file("key", "customid5")
    check("bind --id 后 scope_file 落在 projects/customid5",
          rcBind == 0 and sf is not None and "customid5" in str(sf), (rcBind, str(sf)))
    check("bind --id 拒绝非法 id", am.main(["bind", str(proj_dir), "--id", ".."]) == 2, None)

    # ⑧ 删除持久性：被删条目不得在下次快照里复活（墓碑）
    am.append_entry(mem5, "删除后不许复活")
    e_del = [e for e in am.read_entries("memory") if "删除后不许复活" in e][0]
    check("前置：删除成功", am.delete_entry("memory", am.entry_id(e_del)).get("ok") is True, None)
    src_del = tmp / "dsh-delete-clash"
    src_del.mkdir(parents=True, exist_ok=True)
    (src_del / "MEMORY.md").write_text(e_del + "\n§\n", encoding="utf-8")
    am.import_from(src_del, journal=False)
    check("被删条目不会被快照拉回主轨",
          not any("删除后不许复活" in e for e in am.read_entries("memory")),
          [e[:10] for e in am.read_entries("memory")])

    # ⑨ 归档轨读失败（OSError）必须中止：当成「空归档」写回会把历史归档抹掉
    am.append_entry(mem5, "归档既有条目Q")
    q_id = am.entry_id([e for e in am.read_entries("memory") if "归档既有条目Q" in e][0])
    am.archive_entry("memory", q_id)
    am.append_entry(mem5, "待归档条目R")
    r_id = am.entry_id([e for e in am.read_entries("memory") if "待归档条目R" in e][0])
    _orig_rt = Path.read_text

    def _boom_rt(self, *a, **k):
        if self.name == "MEMORY-archive.md":
            raise PermissionError(13, "simulated")
        return _orig_rt(self, *a, **k)

    Path.read_text = _boom_rt
    try:
        res_ro = am.archive_entry("memory", r_id)
    finally:
        Path.read_text = _orig_rt
    check("归档轨读失败时中止：历史归档仍在、主轨条目未丢",
          res_ro.get("ok") is False
          and any("归档既有条目Q" in e for e in am.read_entries("archive-memory"))
          and any("待归档条目R" in e for e in am.read_entries("memory")), res_ro)

    # ⑩ 源侧只剩「已归档/已删除」条目时，私有层**其它有效条目不得被整份写空**
    am.append_entry(mem5, "必须保留的甲")
    am.append_entry(mem5, "必须保留的乙")
    am.append_entry(mem5, "本条将被删除")
    e_kill = [e for e in am.read_entries("memory") if "本条将被删除" in e][0]
    check("前置：删除成功", am.delete_entry("memory", am.entry_id(e_kill)).get("ok") is True, None)
    src_only_killed = tmp / "dsh-only-killed"
    src_only_killed.mkdir(parents=True, exist_ok=True)
    (src_only_killed / "MEMORY.md").write_text(e_kill + "\n§\n", encoding="utf-8")
    am.import_from(src_only_killed, journal=False)
    tail_now = am.read_entries("memory")
    check("源侧只剩已删除条目时，私有层其它条目全部保留",
          any("必须保留的甲" in e for e in tail_now) and any("必须保留的乙" in e for e in tail_now),
          [e[:10] for e in tail_now])
    check("被删除条目不因这次导入复活",
          not any("本条将被删除" in e for e in tail_now), None)

    # ⑪ archive 侧的防复活（不只 delete 侧）
    am.append_entry(mem5, "归档后不许复活的丙")
    e_arc2 = [e for e in am.read_entries("memory") if "归档后不许复活的丙" in e][0]
    check("前置：归档成功", am.archive_entry("memory", am.entry_id(e_arc2)).get("ok") is True, None)
    src_arc2 = tmp / "dsh-arc-only"
    src_arc2.mkdir(parents=True, exist_ok=True)
    (src_arc2 / "MEMORY.md").write_text(e_arc2 + "\n§\n", encoding="utf-8")
    st_arc2 = am.import_from(src_arc2, journal=False)
    check("已归档条目不被导入拉回、且其它条目仍在",
          not any("归档后不许复活的丙" in e for e in am.read_entries("memory"))
          and any("必须保留的甲" in e for e in am.read_entries("memory")), st_arc2)

    # ⑫ inject：branch=None + 已绑定 id 用绑定路径探分支；branch="" 只给无标记条目
    _orig_br2 = am._current_branch
    am._current_branch = lambda cwd=None: ("probe-bound"
                                           if cwd and str(Path(cwd)) == str(proj_dir) else "probe-cwd")
    try:
        d_bind = am.inject_build("customid5", None, 5000)
    finally:
        am._current_branch = _orig_br2
    check("inject 传已绑定 id 且 branch=None 时按绑定路径探分支",
          d_bind["branch"] == "probe-bound", d_bind["branch"])
    d_empty = am.inject_build(str(proj_dir), "", 5000)
    key_empty = d_empty["sections"][2]["entries"]
    check("branch='' 视为未知分支（只给无标记条目、不注入 dev 条目）",
          d_empty["branch"] == "" and all("[git " not in e for e in key_empty), key_empty)

    # ⑬ 匹配契约第三形态：用「去掉前缀的正文」也能归档
    _pid_now, _ = am.resolve_project(str(proj_dir))
    _pdir_now = mem / "projects" / _pid_now
    _pdir_now.mkdir(parents=True, exist_ok=True)
    am.append_entry(_pdir_now / "KEY.md", "按正文匹配的条目D")
    body_d = am.entry_body([e for e in am.read_entries("key", str(proj_dir)) if "按正文匹配的条目D" in e][0])
    res_body = am.archive_entry("key", body_d, str(proj_dir))
    check("按「去前缀纯正文」精确匹配归档成功",
          res_body.get("ok") is True and body_d.startswith("按正文匹配的条目D"), res_body.get("ok"))

    # ⑭ delete 作用域守卫：agents / archive-*
    check("delete 拒绝 agents（不按 § 分条）", am.delete_entry("agents", "x").get("ok") is False, None)
    check("delete 拒绝 archive-memory", am.delete_entry("archive-memory", "x").get("ok") is False, None)

    # ⑮ 墓碑坏行必须**中止**（不是跳过）：跳过 = 已删除的条目下次快照又活过来，
    #    而且 import 还会报 [OK] / rc=0（AGY 第 24 轮复核实测把删过的条目写回了主轨）。
    tomb5 = mem / am.TOMBSTONE_FILE
    tomb_bak5 = tomb5.read_text(encoding="utf-8") if tomb5.exists() else None
    tomb5.write_text('123\nnull\n[]\n"x"\n{"rel": "MEMORY.md", "id": "deadbeef"}\n',
                     encoding="utf-8")
    raised5 = False
    try:
        try:
            am._tomb_load()
        except OSError:
            raised5 = True
    finally:
        if tomb_bak5 is None:
            try:
                tomb5.unlink()
            except Exception:
                pass
        else:
            tomb5.write_text(tomb_bak5, encoding="utf-8")
    check("墓碑坏行必须中止（不得静默跳过）", raised5, None)

    # ⑯ branch="" 必须真的排除 dev 条目（先前 KEY.md 里没有 dev 条目 -> 判据假绿）
    _pid_q, _ = am.resolve_project(str(proj_dir))   # bind 之后 key5 已不是解析目标
    _kq = mem / "projects" / _pid_q / "KEY.md"
    _kq.parent.mkdir(parents=True, exist_ok=True)
    am.append_entry(_kq, "无标记条目U")
    am.append_entry(_kq, "dev 条目V", branch="dev")
    _orig_br3 = am._current_branch
    am._current_branch = lambda cwd=None: "dev"
    try:
        d_q = am.inject_build(str(proj_dir), "", 5000)
    finally:
        am._current_branch = _orig_br3
    q_entries = d_q["sections"][2]["entries"]
    check("branch='' 时保持未知分支：保留无标记、排除 dev 条目",
          d_q["branch"] == "" and any("无标记条目U" in e for e in q_entries)
          and not any("dev 条目V" in e for e in q_entries), q_entries)

    # ⑰ delete 作用域守卫：文件里确实存在可命中的真实内容（先前用 "x" -> 假绿）
    _okD3, p_daily3 = am.append_daily("真实日志行W", branch="main")
    daily_line3 = [l for l in p_daily3.read_text(encoding="utf-8").splitlines() if "真实日志行W" in l][0]
    daily_before3 = p_daily3.read_text(encoding="utf-8")
    check("delete daily 命中真实行仍被拒绝且文件未变",
          am.delete_entry("daily", daily_line3).get("ok") is False
          and p_daily3.read_text(encoding="utf-8") == daily_before3, None)
    # 整份文件正文也必须被拒：daily 不按 § 分条，交给 _match_entries 会命中整块
    _res_daily_block = am.delete_entry("daily", p_daily3.read_text(encoding="utf-8").strip())
    check("delete daily 以整份文件正文调用仍被拒绝（守卫必须真的在）",
          _res_daily_block.get("ok") is False
          and "不支持" in str(_res_daily_block.get("reason", ""))
          and p_daily3.read_text(encoding="utf-8") == daily_before3, _res_daily_block)
    # archive-user 同样要有真条目才证明守卫有效
    am.append_entry(mem / "USER.md", "用户归档探针U2")
    e_u2 = [e for e in am.read_entries("user") if "用户归档探针U2" in e][0]
    check("前置：USER 归档成功", am.archive_entry("user", am.entry_id(e_u2)).get("ok") is True, None)
    au2 = am.read_entries("archive-user")
    check("delete archive-user 命中真实条目仍被拒绝",
          bool(au2) and am.delete_entry("archive-user", am.entry_id(au2[0])).get("ok") is False, au2[:1])
    agents3 = mem / "AGENTS.md"
    agents3.write_text("规则行X\n", encoding="utf-8")
    check("delete agents 命中真实行仍被拒绝",
          am.delete_entry("agents", "规则行X").get("ok") is False
          and agents3.read_text(encoding="utf-8") == "规则行X\n", None)
    # 归档轨此刻未必有内容（上面几条用例会把条目搬走）：先确保有一条真条目，
    # 否则原来的 `if arc_entries3:` 会让这条判据静默跳过（AGY 第 23 轮复核指出）。
    if not am.read_entries("archive-memory"):
        am.append_entry(mem / "MEMORY-archive.md", "归档删除探针X")
    arc_entries3 = am.read_entries("archive-memory")
    check("delete archive-memory 命中真实条目仍被拒绝",
          bool(arc_entries3)
          and am.delete_entry("archive-memory", am.entry_id(arc_entries3[0])).get("ok") is False,
          arc_entries3[:1])

    # ⑱ 混合来源：有效条目 + 已归档 + 已删除，只保留有效条目（MEMORY 与项目 KEY 各一）
    am.append_entry(mem5, "有效条目X")
    am.append_entry(mem5, "将归档条目A")
    am.append_entry(mem5, "将删除条目B")
    eA3 = [e for e in am.read_entries("memory") if "将归档条目A" in e][0]
    eB3 = [e for e in am.read_entries("memory") if "将删除条目B" in e][0]
    eX3 = [e for e in am.read_entries("memory") if "有效条目X" in e][0]
    am.archive_entry("memory", am.entry_id(eA3))
    am.delete_entry("memory", am.entry_id(eB3))
    src_mix = tmp / "dsh-mixed"
    src_mix.mkdir(parents=True, exist_ok=True)
    (src_mix / "MEMORY.md").write_text("\n§\n".join([eX3, eA3, eB3]) + "\n", encoding="utf-8")
    am.import_from(src_mix, journal=False)
    mix_now = am.read_entries("memory")
    check("混合来源导入只保留有效条目（归档/删除的不复活）",
          any("有效条目X" in e for e in mix_now)
          and not any("将归档条目A" in e for e in mix_now)
          and not any("将删除条目B" in e for e in mix_now), [e[:12] for e in mix_now])
    # 项目 KEY 轨同样验一遍
    _pid_k3, _ = am.resolve_project(str(proj_dir))
    _kdir3 = mem / "projects" / _pid_k3
    am.append_entry(_kdir3 / "KEY.md", "项目有效K")
    am.append_entry(_kdir3 / "KEY.md", "项目归档K")
    ek_a3 = [e for e in am.read_entries("key", str(proj_dir)) if "项目归档K" in e][0]
    ek_x3 = [e for e in am.read_entries("key", str(proj_dir)) if "项目有效K" in e][0]
    am.archive_entry("key", am.entry_id(ek_a3), str(proj_dir))
    src_k3 = tmp / "dsh-key-mixed"
    (src_k3 / "projects" / _pid_k3).mkdir(parents=True, exist_ok=True)
    (src_k3 / "projects" / _pid_k3 / "KEY.md").write_text("\n§\n".join([ek_x3, ek_a3]) + "\n",
                                                          encoding="utf-8")
    am.import_from(src_k3, journal=False)
    key_mix3 = am.read_entries("key", str(proj_dir))
    check("项目 KEY 轨混合来源同样只保留有效条目",
          any("项目有效K" in e for e in key_mix3) and not any("项目归档K" in e for e in key_mix3),
          [e[:12] for e in key_mix3])

    # ⑲ entry_body 匹配必须能剥掉 [git dev] 前缀
    am.append_entry(_kq, "带分支正文D2", branch="dev")
    e_d2 = [e for e in am.read_entries("key", str(proj_dir)) if "带分支正文D2" in e][0]
    body_d2 = am.entry_body(e_d2)
    res_d2 = am.archive_entry("key", body_d2, str(proj_dir))
    check("带 [git dev] 前缀的条目可用去前缀正文匹配归档",
          res_d2.get("ok") is True and body_d2 == "带分支正文D2", (res_d2.get("ok"), body_d2))

    # ⑳ 墓碑读失败时导入不得复活、不得抛栈（逐文件兜底）
    am.append_entry(mem5, "墓碑失败探针Z")
    e_z3 = [e for e in am.read_entries("memory") if "墓碑失败探针Z" in e][0]
    am.delete_entry("memory", am.entry_id(e_z3))
    src_z3 = tmp / "dsh-tomb-fail"
    src_z3.mkdir(parents=True, exist_ok=True)
    (src_z3 / "MEMORY.md").write_text(e_z3 + "\n§\n", encoding="utf-8")
    _orig_rt3 = Path.read_text

    def _boom_rt3(self, *a, **k):
        if self.name == am.TOMBSTONE_FILE:
            raise PermissionError(13, "simulated")
        return _orig_rt3(self, *a, **k)

    Path.read_text = _boom_rt3
    try:
        st_z3 = am.import_from(src_z3, journal=False)
    finally:
        Path.read_text = _orig_rt3
    # 归档轨在 import 侧读失败：跳过该文件、failed>=1、已归档条目不复活
    am.append_entry(mem5, "归档轨读失败探针Y")
    e_y3 = [e for e in am.read_entries("memory") if "归档轨读失败探针Y" in e][0]
    check("前置：Y 归档成功", am.archive_entry("memory", am.entry_id(e_y3)).get("ok") is True, None)
    src_y3 = tmp / "dsh-arc-readfail"
    src_y3.mkdir(parents=True, exist_ok=True)
    (src_y3 / "MEMORY.md").write_text(e_y3 + "\n§\n", encoding="utf-8")
    _orig_rt4 = Path.read_text

    def _boom_rt4(self, *a, **k):
        if self.name == "MEMORY-archive.md":
            raise PermissionError(13, "simulated")
        return _orig_rt4(self, *a, **k)

    Path.read_text = _boom_rt4
    try:
        st_y3 = am.import_from(src_y3, journal=False)
    finally:
        Path.read_text = _orig_rt4
    check("import 遇归档轨读失败：跳过该文件、failed>=1、已归档条目不复活",
          st_y3.get("failed", 0) >= 1
          and not any("归档轨读失败探针Y" in e for e in am.read_entries("memory")), st_y3)

    check("墓碑读失败时逐文件跳过、不复活、不抛栈",
          st_z3.get("failed", 0) >= 1
          and not any("墓碑失败探针Z" in e for e in am.read_entries("memory")), st_z3)

    # ㉑ 预置 junction 越界：导入被拒、外部目录无写入
    outside3 = tmp / "outside-junc"
    outside3.mkdir(parents=True, exist_ok=True)
    junc3 = mem / "projects" / "juncproj"
    made3 = False
    try:
        made3 = subprocess.run(["cmd", "/c", "mklink", "/J", str(junc3), str(outside3)],
                               capture_output=True, text=True).returncode == 0
    except Exception:
        made3 = False
    if not made3:
        # 无 mklink（或非 Windows）时回退 symlink：这段必须在 if made3 之前，
        # 否则建好链接后不会回头跑下面的导入校验（第 15 轮复查抓到的死代码）。
        try:
            os.symlink(str(outside3), str(junc3), target_is_directory=True)
            made3 = True
        except Exception:
            made3 = False
    if made3:
        src_j3 = tmp / "dsh-junc"
        (src_j3 / "projects" / "juncproj").mkdir(parents=True, exist_ok=True)
        am.append_entry(src_j3 / "projects" / "juncproj" / "KEY.md", "越界探针J")
        st_j3 = am.import_from(src_j3, journal=False)
        check("junction/symlink 预置越界时导入被拒、外部无写入",
              st_j3.get("failed", 0) >= 1 and not (outside3 / "KEY.md").exists(), st_j3)
        # append/inject/read 走的是 _project_file（不经过 _inside_memory），
        # 这里必须单独证明它也会拦——否则去掉 .resolve() 仍会全绿（第 16 轮复查）。
        check("_project_file 对预置链接返回 None（项目作用域落点越界）",
              am.scope_file("key", "juncproj") is None, str(am.scope_file("key", "juncproj")))
        _rc_app3 = am.main(["append", "key", "--project", "juncproj", "--text", "越界写入X"])
        check("CLI append key 经链接越界被拒、外部无写入",
              _rc_app3 != 0 and not (outside3 / "KEY.md").exists(), _rc_app3)
        try:
            if junc3.is_symlink():
                junc3.unlink()
            else:
                os.rmdir(str(junc3))
        except Exception:
            pass
    else:
        _outside_file3 = outside3 / "KEY.md"
        check("无法创建 junction/symlink 时，_inside_memory 仍判外部路径为层外",
              am._inside_memory(_outside_file3) is False, str(_outside_file3))

    # ㉒ bind --id 拒绝尾随换行等非法名
    check("bind --id 拒绝尾随换行", am.main(["bind", str(proj_dir), "--id", "abc\n"]) == 2, None)

    # ㉓ init 的归档表头是「空占位」：不得永久挡住源侧历史归档的首次导入
    mem_ph = tmp / "mem-placeholder"
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(mem_ph)
    am.ensure_layout()
    src_ph = tmp / "dsh-placeholder"
    src_ph.mkdir(parents=True, exist_ok=True)
    (src_ph / "MEMORY-archive.md").write_text("[id:aaaa1111] [2026-01-01] 历史归档甲\n",
                                              encoding="utf-8")
    (src_ph / "USER-archive.md").write_text("[id:bbbb2222] [2026-01-02] 历史归档乙\n",
                                            encoding="utf-8")
    _old_ts = time.time() - 86400
    for _n in ("MEMORY-archive.md", "USER-archive.md"):
        os.utime(src_ph / _n, (_old_ts, _old_ts))     # 源侧更旧：旧实现会永久跳过
    st_ph = am.import_from(src_ph, journal=False)
    check("归档表头占位不挡首次导入：两份历史归档都进来了",
          "历史归档甲" in (mem_ph / "MEMORY-archive.md").read_text(encoding="utf-8")
          and "历史归档乙" in (mem_ph / "USER-archive.md").read_text(encoding="utf-8"), st_ph)

    # ㉔ 私有层归档只有表头时，export 不得把目标侧历史归档覆写成空表头
    tgt_ph = tmp / "export-target-ph"
    tgt_ph.mkdir(parents=True, exist_ok=True)
    (tgt_ph / "MEMORY-archive.md").write_text("[id:cccc3333] [2026-01-03] 目标历史归档\n",
                                              encoding="utf-8")
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(tmp / "mem-empty-arch")
    am.ensure_layout()
    st_ex = am.export_to(tgt_ph)
    check("空表头 export 不抹目标历史归档",
          "目标历史归档" in (tgt_ph / "MEMORY-archive.md").read_text(encoding="utf-8"), st_ex)
    am.export_to(tgt_ph, force=True)
    check("--force 仍是逃生口（可显式覆盖）",
          "目标历史归档" not in (tgt_ph / "MEMORY-archive.md").read_text(encoding="utf-8"), None)
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(mem)

    # ㉕ 源侧归档只有表头（mtime 更新）：不得覆写私有层历史归档
    mem_a2 = tmp / "mem-arc-src-header"
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(mem_a2)
    mem_a2.mkdir(parents=True, exist_ok=True)
    (mem_a2 / "projects").mkdir(exist_ok=True)
    (mem_a2 / "config.yaml").write_text("sync:\n  enabled: true\n", encoding="utf-8")
    (mem_a2 / "MEMORY-archive.md").write_text(
        am.ARCHIVE_HEADER + "\n[id:99990002] [2026-01-01] 私有层历史丙\n", encoding="utf-8")
    _old_a2 = time.time() - 3600
    os.utime(mem_a2 / "MEMORY-archive.md", (_old_a2, _old_a2))
    src_a2 = tmp / "dsh-arc-header-only"
    src_a2.mkdir(parents=True, exist_ok=True)
    (src_a2 / "MEMORY-archive.md").write_text(am.ARCHIVE_HEADER, encoding="utf-8")
    st_a2 = am.import_from(src_a2, journal=False)
    check("源侧归档只有表头时不覆写私有层历史",
          "私有层历史丙" in (mem_a2 / "MEMORY-archive.md").read_text(encoding="utf-8")
          and st_a2.get("skipped", 0) >= 1, st_a2)
    am.import_from(src_a2, force=True, journal=False)
    check("--force 仍可显式覆盖私有归档",
          "私有层历史丙" not in (mem_a2 / "MEMORY-archive.md").read_text(encoding="utf-8"), None)
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(mem)

    # ㉖ export 读源失败：不得抹空目标（严格读 + 逐文件 failed）
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(tmp / "mem-exp-fail")
    am.ensure_layout()
    (tmp / "mem-exp-fail" / "MEMORY.md").write_text("[id:7777] 源有效\n", encoding="utf-8")
    dst_ef = tmp / "dst-exp-fail"
    dst_ef.mkdir(parents=True, exist_ok=True)
    (dst_ef / "MEMORY.md").write_text("目标有效内容\n", encoding="utf-8")
    _orig_rt5 = Path.read_text

    def _boom_rt5(self, *a, **k):
        if self.parent.name == "mem-exp-fail" and self.name == "MEMORY.md":
            raise PermissionError(13, "simulated")
        return _orig_rt5(self, *a, **k)

    Path.read_text = _boom_rt5
    try:
        st_ef = am.export_to(dst_ef, force=True)
    finally:
        Path.read_text = _orig_rt5
    check("export 读源失败：计 failed 且目标未被抹空",
          st_ef.get("failed", 0) >= 1
          and (dst_ef / "MEMORY.md").read_text(encoding="utf-8").strip() == "目标有效内容", st_ef)
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(mem)

    # ㉗ import-agents 读源失败不得抹掉共享规则（--force 同样）
    mem_ag = tmp / "mem-agents-fail"
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(mem_ag)
    mem_ag.mkdir(parents=True, exist_ok=True)
    (mem_ag / "projects").mkdir(exist_ok=True)
    (mem_ag / "config.yaml").write_text("sync:\n  enabled: true\n", encoding="utf-8")
    _keep_ag = "# 重要共享规则\n禁止删库\n"
    (mem_ag / "AGENTS.md").write_text(_keep_ag, encoding="utf-8")
    _src_ag = tmp / "AGENTS.md"
    _src_ag.write_text("# 新规则\n", encoding="utf-8")
    _orig_rt6 = Path.read_text

    def _boom_rt6(self, *a, **k):
        if self == _src_ag:
            raise PermissionError(13, "simulated")
        return _orig_rt6(self, *a, **k)

    Path.read_text = _boom_rt6
    _orig_dsh6 = am.dsh_agents
    try:
        _res_ag = am.import_agents_md(force=True, source=_src_ag)
        am.dsh_agents = lambda: _src_ag
        try:
            _rc_ag = am.main(["import-agents", "--force"])
        finally:
            am.dsh_agents = _orig_dsh6
    finally:
        Path.read_text = _orig_rt6
    check("import-agents 读源失败返回 error/rc=1 且共享规则零字节未变",
          _res_ag == "error" and _rc_ag == 1
          and (mem_ag / "AGENTS.md").read_text(encoding="utf-8") == _keep_ag, (_res_ag, _rc_ag))
    check("--force 正常路径仍可覆盖共享规则",
          am.import_agents_md(force=True, source=_src_ag) == "copied"
          and (mem_ag / "AGENTS.md").read_text(encoding="utf-8").strip() == "# 新规则", None)
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(mem)

    # ------------------------------------------------------------------ #
    # 第 20 轮自查：根级落点围栏 / 严格读 / 目录探测不抛栈
    # 每条判据都对准一条「会静默造成损坏或整条失败」的具体路径。
    # ------------------------------------------------------------------ #
    mem20 = tmp / "mem20"
    mem20.mkdir(parents=True, exist_ok=True)
    outside = tmp / "outside20"
    outside.mkdir(parents=True, exist_ok=True)
    _orig_md = am.memory_dir
    am.memory_dir = lambda: mem20
    try:
        # (a) 真实越界：daily 换成指向层外的目录 junction（mklink /J 不需要管理员）
        made = subprocess.run(["cmd", "/c", "mklink", "/J",
                               str(mem20 / "daily"), str(outside)],
                              capture_output=True, text=True)
        if made.returncode == 0:
            check("daily 被换成层外 junction 时 scope_file 返回 None",
                  am.scope_file("daily") is None, None)
            ok_d, _path_d = am.append_daily("越界试探")
            leaked = sorted(q.name for q in outside.glob("*.md"))
            check("append_daily 对层外 junction 拒绝写入且层外零文件",
                  ok_d is False and leaked == [], (ok_d, leaked))
        else:
            check("daily 被换成层外 junction 时 scope_file 返回 None", False,
                  "mklink 失败: " + (made.stderr or made.stdout).strip())

        # (b) 根级六个作用域 + 归档落点必须统一经 _landing（第 20 轮把根级围栏从
        #     `_inside_memory` 升级成「父目录必须正是该轨目录」，收口点随之改名）
        _orig_ld = am._landing
        am._landing = lambda _rel: None
        try:
            nulls = {s: am.scope_file(s) for s in
                     ("memory", "user", "agents", "archive-memory", "archive-user", "daily")}
            nulls["archive-target-memory"] = am._archive_target("memory")
            nulls["archive-target-user"] = am._archive_target("user")
        finally:
            am._landing = _orig_ld
        check("根级六作用域 + 归档落点全部经 _landing 围栏",
              all(v is None for v in nulls.values()), nulls)

        # (c) _backup 读失败不得把上一次留档覆盖成空
        (mem20 / "MEMORY.md").write_text("# MEM\n\n[id:aaaaaaaa] [2026-01-01] 旧\n", encoding="utf-8")
        old_backup = mem20.parent / "archive" / "tag20" / "MEMORY.md"
        old_backup.parent.mkdir(parents=True, exist_ok=True)
        old_backup.write_text("OLD-ARCHIVE\n", encoding="utf-8")
        _orig_rt20 = Path.read_text

        def _boom_bk(self, *a, **k):
            if self.name == "MEMORY.md" and self.parent == mem20:
                raise PermissionError(13, "simulated")
            return _orig_rt20(self, *a, **k)

        Path.read_text = _boom_bk
        try:
            am._backup(mem20 / "MEMORY.md", "tag20")
        finally:
            Path.read_text = _orig_rt20
        check("_backup 源不可读时旧留档零字节未变",
              old_backup.read_text(encoding="utf-8") == "OLD-ARCHIVE\n", None)

        # (d) append_entry：正文尾随 §（无换行）不能被粘成一条
        f_glue = mem20 / "glue.md"
        f_glue.write_text("# MEM\n\n[id:bbbbbbbb] [2026-01-01] 旧条目§", encoding="utf-8")
        am.append_entry(f_glue, "新条目", "")
        got = f_glue.read_text(encoding="utf-8")
        check("尾随 §（无换行）追加后仍是两条且不粘条",
              len(am.split_entries(got)) == 2 and "§[id:" not in got,
              (len(am.split_entries(got)), got[-70:]))

        # (e) append_entry：末行缺换行的正常正文，追加后得到两条
        f_nonl = mem20 / "nonl.md"
        f_nonl.write_text("# MEM\n\n[id:cccccccc] [2026-01-01] 旧条目", encoding="utf-8")
        am.append_entry(f_nonl, "第二条", "")
        got2 = f_nonl.read_text(encoding="utf-8")
        check("末行缺换行时追加仍得到两条（补了分隔行）",
              len(am.split_entries(got2)) == 2, got2[-90:])

        # (f) append_entry 读失败：返回 False 且文件一字未动
        f_deny = mem20 / "deny.md"
        keep = "# MEM\n\n[id:dddddddd] [2026-01-01] 旧条目\n§\n"
        f_deny.write_text(keep, encoding="utf-8")

        def _boom_rt20b(self, *a, **k):
            if self == f_deny:
                raise PermissionError(13, "simulated")
            return _orig_rt20(self, *a, **k)

        Path.read_text = _boom_rt20b
        try:
            r_deny = am.append_entry(f_deny, "不该写进去", "")
        finally:
            Path.read_text = _orig_rt20
        check("append_entry 读失败返回 False 且文件未变",
              r_deny is False and f_deny.read_text(encoding="utf-8") == keep, (r_deny,))

        # (g) _rewrite_entries 读失败：不得写空文件头
        f_rw = mem20 / "rw.md"
        keep_rw = "# MEM\n\n[id:eeeeeeee] [2026-01-01] 保留\n§\n"
        f_rw.write_text(keep_rw, encoding="utf-8")

        def _boom_rt20c(self, *a, **k):
            if self == f_rw:
                raise PermissionError(13, "simulated")
            return _orig_rt20(self, *a, **k)

        Path.read_text = _boom_rt20c
        try:
            r_rw = am._rewrite_entries(f_rw, ["[id:ffffffff] [2026-01-01] 新"], "# MEM")
        finally:
            Path.read_text = _orig_rt20
        check("_rewrite_entries 读失败返回 False 且文件头未被抹掉",
              r_rw is False and f_rw.read_text(encoding="utf-8") == keep_rw, (r_rw,))

        # (h) _rel_files：projects 的 iterdir 抛 EACCES 时逐项跳过、不整条抛栈
        src20 = tmp / "src20"
        (src20 / "projects").mkdir(parents=True, exist_ok=True)
        (src20 / "MEMORY.md").write_text("# MEM\n", encoding="utf-8")
        _orig_it = Path.iterdir

        def _boom_it(self):
            if self == src20 / "projects":
                raise PermissionError(13, "simulated")
            return _orig_it(self)

        Path.iterdir = _boom_it
        try:
            rels = [r for _q, r in am._rel_files(src20)]
        finally:
            Path.iterdir = _orig_it
        check("_rel_files 遇 iterdir EACCES 逐项跳过、仍收全局文件",
              rels == ["MEMORY.md"], rels)

        # (i) 显式来源探测失败：必须报 error，**绝不**回退到可读的默认来源
        # 关键在「默认来源是可读的」——回退会真的把默认规则写进共享 AGENTS.md，
        # 若只是让所有路径都报错，回退与正确行为无法区分（判据会假绿）。
        shared_keep = "# 共享规则\n禁止删库\n"
        (mem20 / "AGENTS.md").write_text(shared_keep, encoding="utf-8")
        default_agents = tmp / "dsh-default-agents.md"
        default_agents.write_text("# 默认规则\n", encoding="utf-8")
        deny_src = tmp / "deny-src.md"
        deny_src.write_text("# 指定来源\n", encoding="utf-8")
        _orig_stat = Path.stat
        _orig_dsh_agents = am.dsh_agents

        def _boom_stat(self, *a, **k):
            if self == deny_src:
                raise PermissionError(13, "simulated")
            return _orig_stat(self, *a, **k)

        am.dsh_agents = lambda: default_agents
        Path.stat = _boom_stat
        try:
            r_miss = am.import_agents_md(source=deny_src)
        finally:
            Path.stat = _orig_stat
            am.dsh_agents = _orig_dsh_agents
        check("显式来源探测 EACCES 报 error，不回退默认来源、共享规则零字节未变",
              r_miss == "error"
              and (mem20 / "AGENTS.md").read_text(encoding="utf-8") == shared_keep,
              r_miss)

        # (i2) 默认候选探测失败：报 error，不猜下一个候选
        _orig_stat5 = Path.stat

        def _boom_stat5(self, *a, **k):
            if self == default_agents:
                raise PermissionError(13, "simulated")
            return _orig_stat5(self, *a, **k)

        am.dsh_agents = lambda: default_agents
        Path.stat = _boom_stat5
        try:
            r_def = am.import_agents_md()
            r_rc = am.main(["import-agents"])
        finally:
            Path.stat = _orig_stat5
            am.dsh_agents = _orig_dsh_agents
        check("默认来源探测 EACCES 报 error 且 CLI 非零退出",
              r_def == "error" and r_rc != 0, (r_def, r_rc))

        # (j) _rel_files 的探测失败必须计入 failed（只打印告警 = 静默漏同步）
        src21 = tmp / "src21"
        (src21 / "projects").mkdir(parents=True, exist_ok=True)
        (src21 / "MEMORY.md").write_text("# MEM\n", encoding="utf-8")
        stats21 = {"copied": 0, "skipped": 0, "missing": 0, "failed": 0, "planned": 0}
        _orig_stat2 = Path.stat

        def _boom_stat2(self, *a, **k):
            if self.name == "USER.md" and self.parent == src21:
                raise PermissionError(13, "simulated")
            return _orig_stat2(self, *a, **k)

        Path.stat = _boom_stat2
        try:
            rels21 = [r for _q, r in am._rel_files(src21, stats21)]
        finally:
            Path.stat = _orig_stat2
        check("_rel_files 单个文件探测 EACCES 计入 failed 且该文件不在结果里",
              stats21["failed"] == 1 and "USER.md" not in rels21 and "MEMORY.md" in rels21,
              (stats21, rels21))

        # (k) import_from 根目录探测失败 / projects 枚举失败都要进 failed，不能报 0
        _orig_stat3 = Path.stat

        def _boom_root(self, *a, **k):
            if self == tmp / "noaccess-src":
                raise PermissionError(13, "simulated")
            return _orig_stat3(self, *a, **k)

        Path.stat = _boom_root
        try:
            st_root = am.import_from(tmp / "noaccess-src", journal=False)
        finally:
            Path.stat = _orig_stat3
        check("import_from 根目录 EACCES 返回 failed=1 且不抛栈",
              st_root.get("failed") == 1 and st_root.get("missing") == 0, st_root)

        src22 = tmp / "src22"
        (src22 / "projects").mkdir(parents=True, exist_ok=True)
        (src22 / "MEMORY.md").write_text("# MEM\n\n一条正文\n", encoding="utf-8")
        _orig_it2 = Path.iterdir

        def _boom_it2(self):
            if self == src22 / "projects":
                raise PermissionError(13, "simulated")
            return _orig_it2(self)

        Path.iterdir = _boom_it2
        try:
            st_enum = am.import_from(src22, journal=False)
        finally:
            Path.iterdir = _orig_it2
        check("import_from 遇 projects 枚举 EACCES 仍复制可读文件并计 failed>=1",
              st_enum.get("failed", 0) >= 1 and st_enum.get("copied", 0) >= 1, st_enum)

        # (l) _backup：exists 之后源被删（FileNotFoundError）不得写出空留档
        old_bk2 = mem20.parent / "archive" / "tag21" / "MEMORY.md"
        old_bk2.parent.mkdir(parents=True, exist_ok=True)
        old_bk2.write_text("OLD2\n", encoding="utf-8")
        _orig_rt21 = Path.read_text

        def _gone(self, *a, **k):
            if self.name == "MEMORY.md" and self.parent == mem20:
                raise FileNotFoundError(2, "gone")
            return _orig_rt21(self, *a, **k)

        Path.read_text = _gone
        try:
            am._backup(mem20 / "MEMORY.md", "tag21")
        finally:
            Path.read_text = _orig_rt21
        check("_backup 源在 exists 后消失时不写空留档（旧留档保留）",
              old_bk2.read_text(encoding="utf-8") == "OLD2\n", None)

        # (m) export_to 目标探测 EACCES 返回 failed=1，不抛栈
        _orig_stat4 = Path.stat

        def _boom_ex(self, *a, **k):
            if self == tmp / "noaccess-dst":
                raise PermissionError(13, "simulated")
            return _orig_stat4(self, *a, **k)

        Path.stat = _boom_ex
        try:
            st_exp = am.export_to(tmp / "noaccess-dst")
        finally:
            Path.stat = _orig_stat4
        check("export_to 目标探测 EACCES 返回 failed=1 且不抛栈",
              st_exp.get("failed") == 1 and st_exp.get("missing") == 0, st_exp)

        # (n) daily/ 枚举失败必须计入 failed：`Path.glob()` 会吞掉 PermissionError
        # 返回空迭代，沿用 glob 会让整个 daily/ 静默漏同步还报成功。
        src23 = tmp / "src23"
        (src23 / "daily").mkdir(parents=True, exist_ok=True)
        (src23 / "daily" / "2026-01-01.md").write_text("# d\n", encoding="utf-8")
        stats23 = {"copied": 0, "skipped": 0, "missing": 0, "failed": 0, "planned": 0}
        _orig_it3 = Path.iterdir

        def _boom_it3(self):
            if self == src23 / "daily":
                raise PermissionError(13, "simulated")
            return _orig_it3(self)

        Path.iterdir = _boom_it3
        try:
            rels23 = [r for _q, r in am._rel_files(src23, stats23)]
        finally:
            Path.iterdir = _orig_it3
        check("daily 枚举 EACCES 计入 failed 且不整条抛栈",
              stats23["failed"] == 1 and not any(r.startswith("daily/") for r in rels23),
              (stats23, rels23))

        # (o) 源在枚举之后消失：--force 不得写空内容、不得报 copied
        src24 = tmp / "src24"
        src24.mkdir(parents=True, exist_ok=True)
        gone_file = src24 / "MEMORY.md"
        gone_file.write_text("# 源\n", encoding="utf-8")
        (mem20 / "MEMORY.md").write_text("# 目标原有内容\n", encoding="utf-8")
        _orig_rt24 = Path.read_text

        def _gone24(self, *a, **k):
            if self == gone_file:
                raise FileNotFoundError(2, "vanished")
            return _orig_rt24(self, *a, **k)

        Path.read_text = _gone24
        try:
            st_gone = am.import_from(src24, force=True, journal=False)
        finally:
            Path.read_text = _orig_rt24
        check("源在枚举后消失时 --force 不写空内容且计 failed",
              st_gone.get("failed", 0) >= 1 and st_gone.get("copied", 0) == 0
              and (mem20 / "MEMORY.md").read_text(encoding="utf-8") == "# 目标原有内容\n",
              st_gone)

        # (p) 大写 .MD 不得被跳过（Windows 上 glob 原本不区分大小写）
        src25 = tmp / "src25"
        (src25 / "daily").mkdir(parents=True, exist_ok=True)
        (src25 / "daily" / "DAY.MD").write_text("# upper\n", encoding="utf-8")
        rels25 = [r for _q, r in am._rel_files(src25)]
        check("daily 下大写 .MD 也被当作记忆文件", rels25 == ["daily/DAY.MD"], rels25)

        # (q) append 只接受「按 § 分条」的轨：agents / 归档轨写进去就再也管不了
        before_agents = (mem20 / "AGENTS.md").read_text(encoding="utf-8")
        rc_ag = am.main(["append", "agents", "--text", "不该写进去"])
        rc_ar = am.main(["append", "archive-memory", "--text", "也不该写"])
        check("append agents / archive-memory 被拒绝且文件未变",
              rc_ag == 1 and rc_ar == 1
              and (mem20 / "AGENTS.md").read_text(encoding="utf-8") == before_agents,
              (rc_ag, rc_ar))

        # (t) projects/ 被换成层外 junction：写 KEY / 写 index 都必须被拒（第 20 轮实测逃逸）
        _base_t = Path(tempfile.mkdtemp(prefix="t20-")); _mem_t = _base_t / "mem"; _out_t = _base_t / "OUT"
        _out_t.mkdir(); _md_orig = am.memory_dir
        am.memory_dir = lambda: _mem_t
        try:
            am.ensure_layout()
            shutil.rmtree(_mem_t / "projects", ignore_errors=True)
            _mk = subprocess.run(["cmd", "/c", "mklink", "/J", str(_mem_t / "projects"), str(_out_t)],
                                 capture_output=True, text=True)
            if _mk.returncode == 0:
                _rc_t = am.main(["append", "key", "--project", "proj123", "--text", "越界T"])
                _rc_b = am.main(["bind", str(_base_t), "--id", "tb000001"])
                _leak = sorted(str(p.relative_to(_out_t)) for p in _out_t.rglob("*") if p.is_file())
                check("projects/ 被换成层外 junction 时 append key 与 bind 都被拒、层外零文件",
                      _rc_t != 0 and _rc_b != 0 and _leak == [], (_rc_t, _rc_b, _leak))
            else:
                check("projects/ 被换成层外 junction 时 append key 与 bind 都被拒、层外零文件",
                      False, "mklink 失败: " + (_mk.stderr or _mk.stdout).strip())
        finally:
            am.memory_dir = _md_orig
            shutil.rmtree(_base_t, ignore_errors=True)

        # (u) projects/<id> 指回记忆根：import 不得跨轨覆写全局 MEMORY.md
        _base_u = Path(tempfile.mkdtemp(prefix="u20-")); _mem_u = _base_u / "mem"
        am.memory_dir = lambda: _mem_u
        try:
            am.ensure_layout()
            _cross = _mem_u / "projects" / "cross"
            _mk2 = subprocess.run(["cmd", "/c", "mklink", "/J", str(_cross), str(_mem_u)],
                                  capture_output=True, text=True)
            _src_u = _base_u / "src"; (_src_u / "projects" / "cross").mkdir(parents=True)
            (_src_u / "projects" / "cross" / "MEMORY.md").write_text(
                "[aaaa1111] [2026-01-01] 跨轨注入\n", encoding="utf-8")
            if _mk2.returncode == 0:
                _st_u = am.import_from(_src_u, journal=False)
                _global_txt = (_mem_u / "MEMORY.md").read_text(encoding="utf-8")
                check("projects/<id> 指回记忆根时 import 被拒、全局 MEMORY.md 未被覆写",
                      _st_u.get("failed", 0) >= 1 and "跨轨注入" not in _global_txt,
                      (_st_u, _global_txt[:40]))
            else:
                check("projects/<id> 指回记忆根时 import 被拒、全局 MEMORY.md 未被覆写",
                      False, "mklink 失败: " + (_mk2.stderr or _mk2.stdout).strip())

            # (v) index.json 读失败时 bind 不得清空既有绑定（第 20 轮实测：一条不剩）
            am.save_index({"projects": {"keep0001": {"path": r"D:\keep\one"}}, "ids": {}})
            _o_rt_v = Path.read_text

            def _boom_idx(self, *a, **k):
                if self.name == "index.json":
                    raise PermissionError(13, "simulated")
                return _o_rt_v(self, *a, **k)

            Path.read_text = _boom_idx
            try:
                _rc_v = am.main(["bind", r"D:\new\proj", "--id", "newv0001"])
            finally:
                Path.read_text = _o_rt_v
            _kept = "keep0001" in (am.load_index().get("projects") or {})
            check("index.json 读失败时 bind 返回非零且既有绑定保留",
                  _rc_v != 0 and _kept, (_rc_v, _kept))

            # (w) 记忆轨读失败：inject_build 不当空内容，errors 上报且可序列化
            (_mem_u / "MEMORY.md").write_text("[cdcd1234] [2026-01-01] 有内容\n", encoding="utf-8")

            def _boom_mem(self, *a, **k):
                if self.name == "MEMORY.md":
                    raise PermissionError(13, "simulated")
                return _o_rt_v(self, *a, **k)

            Path.read_text = _boom_mem
            try:
                _res_w = am.inject_build(None, branch="", budget=4000)
            finally:
                Path.read_text = _o_rt_v
            _json_ok = True
            try:
                json.dumps(_res_w, ensure_ascii=False)
            except Exception:
                _json_ok = False
            check("inject_build 读轨失败时 errors 非空、不当空内容、结果仍可 JSON 序列化",
                  bool(_res_w.get("errors")) and _json_ok, _res_w.get("errors"))

            # (x) 非 UTF-8 来源：拒绝写回替换字符（此前 errors="replace" 静默改写正文）
            _src_x = _base_u / "srcx"; _src_x.mkdir()
            (_src_x / "MEMORY.md").write_bytes("[11112222] [2026-01-01] 中文GBK".encode("gbk"))
            (_mem_u / "MEMORY.md").write_text("[keep0002] [2026-01-01] 保留我\n", encoding="utf-8")
            _st_x = am.import_from(_src_x, journal=False)
            _body_x = (_mem_u / "MEMORY.md").read_text(encoding="utf-8")
            check("非 UTF-8 来源被拒写（failed 计数、目标未被替换字符污染）",
                  _st_x.get("failed", 0) >= 1 and "\ufffd" not in _body_x and "保留我" in _body_x,
                  (_st_x, _body_x[:40]))
        finally:
            am.memory_dir = _md_orig
            shutil.rmtree(_base_u, ignore_errors=True)

        # (y) --branch 里的换行/§ 必须折叠：否则切出没有 id 的残片、那条记忆再也管不了
        _base_y = Path(tempfile.mkdtemp(prefix="y20-")); _mem_y = _base_y / "mem"
        am.memory_dir = lambda: _mem_y
        try:
            am.ensure_layout()
            buf_y = io.StringIO()
            with contextlib.redirect_stdout(buf_y):
                am.main(["append", "memory", "--text", "hello", "--branch", "dev\n§\ninjected"])
            _ents_y = am.split_entries((_mem_y / "MEMORY.md").read_text(encoding="utf-8"))
            check("--branch 含换行/§ 时条目仍是 1 条且 id 可读",
                  len(_ents_y) == 1 and bool(am.entry_id(_ents_y[0])),
                  ([am.entry_id(e) for e in _ents_y], len(_ents_y)))

            # (z) 文件以 `# 标题` 开头时首条 id 仍可读（否则按 id 归档/删除第一条永远不命中）
            _keyz = _mem_y / "projects" / "k1k1" / "KEY.md"; _keyz.parent.mkdir(parents=True, exist_ok=True)
            _keyz.write_text("# KEY\n\n[id:ffff9999] [2026-01-01] 首条\n", encoding="utf-8")
            _ents_z = am.split_entries(_keyz.read_text(encoding="utf-8"))
            check("`# 标题` 不再黏进首条：首条 id 可读且标题不在条目正文里",
                  len(_ents_z) == 1 and am.entry_id(_ents_z[0]) == "ffff9999"
                  and "# KEY" not in _ents_z[0], _ents_z)

            # (aa) export：目标侧只有空表头的归档轨不得被 mtime 挡住真实历史
            _hdr_y = (_mem_y / "MEMORY-archive.md").read_text(encoding="utf-8")
            (_mem_y / "MEMORY-archive.md").write_text(
                _hdr_y + "\n§\n\n[eeee5555] [2026-01-01] 私有归档真条目\n", encoding="utf-8")
            _dst_y = _base_y / "dst"; _dst_y.mkdir()
            (_dst_y / "MEMORY-archive.md").write_text(_hdr_y, encoding="utf-8")
            _future = time.time() + 60
            os.utime(_dst_y / "MEMORY-archive.md", (_future, _future))
            _st_aa = am.export_to(_dst_y)
            _exported = (_dst_y / "MEMORY-archive.md").read_text(encoding="utf-8")
            check("export 目标侧只有空表头（mtime 更新）时仍导出真实归档",
                  "私有归档真条目" in _exported, (_st_aa, _exported[:40]))
        finally:
            am.memory_dir = _md_orig
            shutil.rmtree(_base_y, ignore_errors=True)

        # (ab) 同目录 symlink 改道：MEMORY.md 指向 config.yaml 时父目录仍相等，
        #      只判父目录会放行 → append 把记忆追加进配置文件（第 21 轮实测）
        _base_b = Path(tempfile.mkdtemp(prefix="ab21-")); _mem_b = _base_b / "mem"
        am.memory_dir = lambda: _mem_b
        try:
            am.ensure_layout()
            _cfg = _mem_b / "config.yaml"
            _cfg_before = _cfg.read_text(encoding="utf-8")
            _lnk = _mem_b / "MEMORY.md"
            _made_lnk = False
            try:
                if _lnk.exists() or _lnk.is_symlink():
                    _lnk.unlink()
                os.symlink(_cfg, _lnk)
                _made_lnk = True
            except OSError:
                _made_lnk = False
            if _made_lnk:
                _rc_ab = am.main(["append", "memory", "--text", "不该进配置"])
                check("MEMORY.md 被换成同目录 config.yaml 的 symlink 时 append 被拒、配置未被污染",
                      _rc_ab != 0 and _cfg.read_text(encoding="utf-8") == _cfg_before,
                      (_rc_ab, _cfg.read_text(encoding="utf-8")[:40]))
            else:
                check("MEMORY.md 被换成同目录 config.yaml 的 symlink 时 append 被拒、配置未被污染",
                      False, "symlink 建不出来（需开发者模式/管理员），本机未验")

            # (ac) NTFS 硬链接：resolve 看不出来，靠 st_nlink>1 拒绝
            _out_hl = _base_b / "OUT"; _out_hl.mkdir()
            _victim = _out_hl / "victim.md"; _victim.write_text("层外原文\n", encoding="utf-8")
            if _lnk.is_symlink():
                _lnk.unlink()
            elif _lnk.exists():
                _lnk.unlink()
            _made_hl = False
            try:
                os.link(_victim, _lnk)
                _made_hl = True
            except OSError:
                _made_hl = False
            if _made_hl:
                _rc_ac = am.main(["append", "memory", "--text", "不该写到层外"])
                check("MEMORY.md 是层外文件的硬链接时 append 被拒、层外文件未变",
                      _rc_ac != 0 and _victim.read_text(encoding="utf-8") == "层外原文\n",
                      (_rc_ac, _victim.read_text(encoding="utf-8")[:30]))
            else:
                check("MEMORY.md 是层外文件的硬链接时 append 被拒、层外文件未变",
                      False, "硬链接建不出来（卷不支持），本机未验")

            # 清理：硬链接是**真实文件**（nlink=2），留在记忆层里会让后续用例被
            # `_landing` 的硬链接守卫正确拒绝——那是产品的对，不是夹具该有的状态。
            try:
                if _lnk.is_symlink() or _lnk.exists():
                    _lnk.unlink()
            except OSError:
                pass

            # (ad) 落点被拒时 inject --json 仍输出合法 JSON，并把错误列进 errors
            _pj_b = _mem_b / "projects"
            shutil.rmtree(_pj_b, ignore_errors=True)
            _outj = _base_b / "OUTJ"; _outj.mkdir()
            _mkj = subprocess.run(["cmd", "/c", "mklink", "/J", str(_pj_b), str(_outj)],
                                  capture_output=True, text=True)
            if _mkj.returncode == 0:
                _buf_ad = io.StringIO()
                with contextlib.redirect_stdout(_buf_ad):
                    _rc_ad = am.main(["inject", "--project", "p1x", "--branch", "main", "--json"])
                try:
                    _dat_ad = json.loads(_buf_ad.getvalue()); _ok_ad = bool(_dat_ad.get("errors"))
                except Exception:
                    _dat_ad, _ok_ad = {}, False
                check("落点被拒时 inject --json 仍是合法 JSON 且 errors 非空",
                      _ok_ad, _buf_ad.getvalue()[:60])
            else:
                check("落点被拒时 inject --json 仍是合法 JSON 且 errors 非空",
                      False, "mklink 失败")

            # (ae) index.json 损坏：bind 返回非零且原文件字节不变（此前会清库）
            if _pj_b.is_symlink() or os.path.isdir(_pj_b):
                try:
                    os.rmdir(_pj_b)          # junction 用 rmdir 移除（rmtree 清不掉）
                except OSError:
                    shutil.rmtree(_pj_b, ignore_errors=True)
            am.ensure_layout()
            _idx = _mem_b / "projects" / "index.json"
            _idx.write_text("{broken json <<<", encoding="utf-8")
            _idx_before = _idx.read_bytes()
            _rc_ae = am.main(["bind", r"D:\new\proj", "--id", "newae001"])
            check("index.json 损坏时 bind 返回非零且原文件字节不变",
                  _rc_ae != 0 and _idx.read_bytes() == _idx_before, (_rc_ae, _idx.read_text(encoding="utf-8")[:30]))

            # (af) 墓碑不可读：必须抛错（旧代码先 .exists() 就静默当空 → 已删条目复活）
            _o_rt_af, _o_ex_af = Path.read_text, Path.exists

            def _boom_tomb(self, *a, **k):
                if self.name == "tombstones.jsonl":
                    raise PermissionError(13, "simulated")
                return _o_rt_af(self, *a, **k)

            def _false_ex_tomb(self, *a, **k):
                if self.name == "tombstones.jsonl":
                    return False
                return _o_ex_af(self, *a, **k)

            Path.read_text, Path.exists = _boom_tomb, _false_ex_tomb
            try:
                _raised_af = False
                try:
                    am._tomb_load()
                except OSError:
                    _raised_af = True
            finally:
                Path.read_text, Path.exists = _o_rt_af, _o_ex_af
            check("墓碑不可读时抛错（不当空、不复活已删条目）", _raised_af, _raised_af)

            # (ag) 归档轨不可读：drop_archived 必须抛错而不是当空
            def _boom_arc(self, *a, **k):
                if self.name == "MEMORY-archive.md":
                    raise PermissionError(13, "simulated")
                return _o_rt_af(self, *a, **k)

            def _false_ex_arc(self, *a, **k):
                if self.name == "MEMORY-archive.md":
                    return False
                return _o_ex_af(self, *a, **k)

            Path.read_text, Path.exists = _boom_arc, _false_ex_arc
            try:
                _raised_ag = False
                try:
                    am.drop_archived("[id:aa000001] [2026-01-01] x\n", "MEMORY.md")
                except OSError:
                    _raised_ag = True
            finally:
                Path.read_text, Path.exists = _o_rt_af, _o_ex_af
            check("归档轨不可读时 drop_archived 抛错（不当空）", _raised_ag, _raised_ag)

            # (ah) 归档轨并集：本地 A + 源侧 B（mtime 更新）都要在
            _hdr_b = (_mem_b / "MEMORY-archive.md").read_text(encoding="utf-8")
            (_mem_b / "MEMORY-archive.md").write_text(
                _hdr_b + "\n§\n\n[id:aa110001] [2026-01-01] 本地归档A\n", encoding="utf-8")
            _src_ah = _base_b / "srcah"; _src_ah.mkdir()
            (_src_ah / "MEMORY-archive.md").write_text(
                _hdr_b + "\n§\n\n[id:bb220002] [2026-01-02] 源侧归档B\n", encoding="utf-8")
            _fut = time.time() + 60
            os.utime(_src_ah / "MEMORY-archive.md", (_fut, _fut))
            _st_ah = am.import_from(_src_ah, journal=False)
            _merged_ah = (_mem_b / "MEMORY-archive.md").read_text(encoding="utf-8")
            check("归档轨 import 按并集合并（本地 A 与源侧 B 都保留）",
                  "本地归档A" in _merged_ah and "源侧归档B" in _merged_ah, _merged_ah[-60:])

            # (ai) export 侧同样并集：目标 X 不被私有层覆盖丢失
            _dst_ai = _base_b / "dstai"; _dst_ai.mkdir()
            (_dst_ai / "MEMORY-archive.md").write_text(
                _hdr_b + "\n§\n\n[id:cc330003] [2026-01-03] 目标独有C\n", encoding="utf-8")
            _st_ai = am.export_to(_dst_ai)
            _out_ai = (_dst_ai / "MEMORY-archive.md").read_text(encoding="utf-8")
            check("归档轨 export 按并集合并（目标独有的 C 不丢）",
                  "目标独有C" in _out_ai and "源侧归档B" in _out_ai, _out_ai[-60:])

            # (aj) 只登记 projects.<pid>、没有顶层 ids 时按 id 认（别派生 cwd 相关 id）
            am.save_index({"projects": {"myprojdemo01": {"path": r"D:\some\proj"}}, "ids": {}})
            _pid_aj, _how_aj = am.resolve_project("myprojdemo01")
            check("只登记 projects.<pid> 无顶层 ids 时 resolve_project 按 id 认",
                  _pid_aj == "myprojdemo01", (_pid_aj, _how_aj))

            # (ak) projects 目录枚举失败：status / list_tree 不崩
            _o_it = Path.iterdir

            def _boom_it_pj(self, *a, **k):
                if self.name == "projects":
                    raise PermissionError(13, "simulated")
                return _o_it(self, *a, **k)

            Path.iterdir = _boom_it_pj
            try:
                _st_ak = am.status()
                _tree_ak = am.list_tree()
                _ok_ak = isinstance(_st_ak, dict) and isinstance(_tree_ak, dict)
            except Exception:
                _ok_ak = False
            finally:
                Path.iterdir = _o_it
            check("projects 枚举 EACCES 时 status/list_tree 不崩", _ok_ak, _ok_ak)

            # (al) 非 UTF-8 文件留档不得把旧留档覆盖成替换字符
            _gbk_al = _base_b / "gbkfile.md"
            _gbk_al.write_bytes("[id:dd440004] [2026-01-04] 中文GBK".encode("gbk"))
            _old_bk = am.memory_dir().parent / "archive" / "tagal" / "gbkfile.md"
            _old_bk.parent.mkdir(parents=True, exist_ok=True)
            _old_bk.write_text("OLD-ARCHIVE-AL\n", encoding="utf-8")
            am._backup(_gbk_al, "tagal")
            check("非 UTF-8 文件不留档（旧留档原样保留、不写替换字符）",
                  _old_bk.read_text(encoding="utf-8") == "OLD-ARCHIVE-AL\n", _old_bk.read_text(encoding="utf-8")[:30])

            # (am) 未闭合的 HTML 注释头不得把整份文件当「空」（否则 export 误判「私有层为空」）
            _mem_am = am.memory_dir()
            _hdr_am = am._entry_header((_mem_am / "MEMORY-archive.md").read_text(encoding="utf-8"))
            _broken = _hdr_am.rstrip()[:-3] + "\n\n[id:ee550005] [2026-01-05] 有内容条目\n"
            check("未闭合注释头时仍能切出条目（不被当成整份前言）",
                  len(am.split_entries(_broken)) == 1
                  and "有内容条目" in am.split_entries(_broken)[0], am.split_entries(_broken))

            # (an) 归档增量不得跨文件泄漏：前一份归档通了，后面的项目 KEY 不能被旧源覆盖
            _src_an = _base_b / "srcan"; (_src_an / "projects" / "p1").mkdir(parents=True)
            (_mem_b / "projects" / "p1").mkdir(parents=True, exist_ok=True)
            (_src_an / "MEMORY-archive.md").write_text(
                _hdr_am + "\n§\n\n[id:an01aaaa] [2026-01-01] 源侧归档B\n", encoding="utf-8")
            (_mem_b / "MEMORY-archive.md").write_text(
                _hdr_am + "\n§\n\n[id:an02bbbb] [2026-01-01] 本地归档A\n", encoding="utf-8")
            (_src_an / "projects" / "p1" / "KEY.md").write_text("OLDER_DSH_KEY\n", encoding="utf-8")
            (_mem_b / "projects" / "p1" / "KEY.md").write_text("NEW_LOCAL_KEY\n", encoding="utf-8")
            _old_t = time.time() - 3600
            os.utime(_src_an / "projects" / "p1" / "KEY.md", (_old_t, _old_t))
            _st_an = am.import_from(_src_an, journal=False)
            check("归档增量不跨文件泄漏（较新的本地项目 KEY 不被旧源覆盖）",
                  (_mem_b / "projects" / "p1" / "KEY.md").read_text(encoding="utf-8") == "NEW_LOCAL_KEY\n",
                  _st_an)

            # (ao) 归档并集：目标={A} 较新、源={A,B} 较旧 → B 仍必须并入
            _src_ao = _base_b / "srcao"; _src_ao.mkdir()
            (_mem_b / "MEMORY-archive.md").write_text(
                _hdr_am + "\n§\n\n[id:ao01aaaa] [2026-01-01] 目标含A\n", encoding="utf-8")
            (_src_ao / "MEMORY-archive.md").write_text(
                _hdr_am + "\n§\n\n[id:ao01aaaa] [2026-01-01] 目标含A\n\n§\n\n[id:ao02bbbb] [2026-01-01] 源侧独有B\n",
                encoding="utf-8")
            _older = time.time() - 7200
            os.utime(_src_ao / "MEMORY-archive.md", (_older, _older))
            _st_ao = am.import_from(_src_ao, journal=False)
            _arc_ao = (_mem_b / "MEMORY-archive.md").read_text(encoding="utf-8")
            check("归档并集：源侧独有 B 在目标较新时仍并入",
                  "源侧独有B" in _arc_ao and "目标含A" in _arc_ao, _st_ao)

            # (ap) index.json 的 ids 类型异常：bind 返回非零且原文件字节不变（不裸抛）
            _idx_bad = _mem_b / "projects" / "index.json"
            _idx_bad.write_text('{"projects": {}, "ids": []}', encoding="utf-8")
            _bad_bytes = _idx_bad.read_bytes()
            try:
                _rc_ap = am.main(["bind", r"D:\x\y", "--id", "ap000001"])
            except Exception as exc:            # 裸抛也算失败
                _rc_ap = f"raised {type(exc).__name__}"
            check("index.json 的 ids 类型异常时 bind 返回非零且不写（不许裸抛）",
                  isinstance(_rc_ap, int) and _rc_ap != 0
                  and _idx_bad.read_bytes() == _bad_bytes, _rc_ap)

            # (aq) 末段为 . 的落点形状必须拒绝（否则会返回目录本身）
            # 用 `..` 而不是 `.`：`Path("daily/.").name == "daily"`，全路径比较本身就能挡住；
            # 而 `daily/..` 会解析回记忆根、与 want 相等，必须靠前置的「末段不许是 . / ..」拦。
            _lq = (am._landing("daily/.."), am._landing("projects/p1/.."))
            check("_landing 拒绝 daily/.. 与 projects/p1/..", _lq[0] is None and _lq[1] is None, _lq)

            # (as) 归档剔除必须真的落盘：源侧未变、目标 mtime 更新时也要把已归档条目
            #      从主轨写掉（否则它永远留在主轨：第 23 轮 codex 审查指出）
            _A = "[id:as01aaaa] [2026-01-01] 已归档条目A"
            _B = "[id:as02bbbb] [2026-01-01] 有效条目B"
            (_mem_b / "MEMORY.md").write_text(_B + "\n\n§\n\n" + _A + "\n", encoding="utf-8")
            (_mem_b / "MEMORY-archive.md").write_text(
                _hdr_am + "\n§\n\n" + _A + "\n", encoding="utf-8")
            _src_as = _base_b / "srcas"; _src_as.mkdir()
            (_src_as / "MEMORY.md").write_text(_B + "\n\n§\n\n" + _A + "\n", encoding="utf-8")
            _old_as = time.time() - 7200
            os.utime(_src_as / "MEMORY.md", (_old_as, _old_as))
            _st_as = am.import_from(_src_as, journal=False)
            _main_as = (_mem_b / "MEMORY.md").read_text(encoding="utf-8")
            check("已归档条目在源侧未变时也会从主轨剔除（不被 mtime 守卫挡住）",
                  "已归档条目A" not in _main_as and "有效条目B" in _main_as, (_st_as, _main_as[:40]))

            # (at) --dry-run 不得创建骨架（未初始化目录上预演前后文件树一致）
            _base_at = Path(tempfile.mkdtemp(prefix="at23-")); _mem_at = _base_at / "mem"
            _src_at = _base_at / "src"; _src_at.mkdir()
            (_src_at / "MEMORY.md").write_text("x\n", encoding="utf-8")
            _md_keep = am.memory_dir
            am.memory_dir = lambda: _mem_at
            try:
                am.main(["import", "--from", str(_src_at), "--dry-run"])
                _created_at = _mem_at.exists()
            finally:
                am.memory_dir = _md_keep
            check("import --dry-run 不创建记忆层骨架", not _created_at, _created_at)
            shutil.rmtree(_base_at, ignore_errors=True)

            # (au) init 骨架创建失败必须返回非零（不能报「就绪」）
            _base_au = Path(tempfile.mkdtemp(prefix="au23-")); _mem_au = _base_au / "mem"
            am.memory_dir = lambda: _mem_au
            _o_mkdir = Path.mkdir

            def _boom_mkdir(self, *a, **k):
                if self.name in ("daily", "projects"):
                    raise PermissionError(13, "simulated")
                return _o_mkdir(self, *a, **k)

            Path.mkdir = _boom_mkdir
            try:
                _rc_au = am.main(["init"])
            finally:
                Path.mkdir = _o_mkdir
                am.memory_dir = _md_orig
            check("init 骨架创建失败时返回非零", _rc_au != 0, _rc_au)
            shutil.rmtree(_base_au, ignore_errors=True)
        finally:
            am.memory_dir = _md_orig
            shutil.rmtree(_base_b, ignore_errors=True)



        # (r) 来源项目 id 不合规时不得落盘：落地目录与 scope_file 的寻址规则不同源
        #     （不合规名的派生 id 是 cwd 相对的），原样落盘就是孤儿——读不回、搜不到、
        #     archive/delete 也寻址不到。此前实测 a b / 中文项目 / 70 字长名 / .hidden
        #     全部被写成 projects/<原名>/KEY.md 且 copied 报成功。
        src26 = tmp / "src26"
        bad_names = ["a b", "中文项目", "a" * 70, ".hidden"]
        for nm in bad_names + ["ok-id", "a.b"]:
            (src26 / "projects" / nm).mkdir(parents=True, exist_ok=True)
            (src26 / "projects" / nm / "KEY.md").write_text(
                f"# KEY\n\n[deadbeef] 来自 {nm}\n", encoding="utf-8")
        st_imp = am.import_from(src26, journal=False)
        landed = (sorted(d.name for d in (mem20 / "projects").iterdir())
                  if (mem20 / "projects").is_dir() else [])
        check("不合规的项目 id 不落盘（计 failed），合规的照常导入",
              st_imp.get("copied", 0) == 2
              and st_imp.get("failed", 0) >= len(bad_names)
              and "ok-id" in landed and "a.b" in landed
              and not any(nm in landed for nm in bad_names),
              (st_imp, landed))
        # (s) 反证「落盘即寻址」：合规导入的那份必须能经 scope_file 读回来
        sp_ok = am.scope_file("key", "ok-id")
        check("合规导入的项目 KEY 能经 scope_file 读回",
              sp_ok is not None and sp_ok.is_file()
              and "来自 ok-id" in sp_ok.read_text(encoding="utf-8"),
              sp_ok)
    finally:
        am.memory_dir = _orig_md

    # (t) AGY 第 23 轮独立复核提出的 6 类反例：这些形状此前 178/178 全绿却一条都不红。
    _base_c = tmp / "ab24"
    _base_c.mkdir()
    _mem_c = _base_c / "memory"
    _out_c = _base_c / "out"
    _out_c.mkdir()
    _md_orig_c = am.memory_dir
    am.memory_dir = lambda: _mem_c

    def _cap(fn):
        _o, _e = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(_o), contextlib.redirect_stderr(_e):
            _rc = fn()
        return _rc, _o.getvalue(), _e.getvalue()

    try:
        am.ensure_layout()
        am.append_entry(_mem_c / "MEMORY.md", "私有层真条目")

        # (t1) 私层文件被换成同目录 symlink：export 不得把层外/跨轨内容当记忆导出去
        _cfg_c = _mem_c / "config.yaml"
        _cfg_txt = _cfg_c.read_text(encoding="utf-8")
        _lnk_t1 = _mem_c / "MEMORY.md"
        _lnk_t1.unlink()
        os.symlink(_cfg_c, _lnk_t1)
        (_out_c / "MEMORY.md").write_text("TARGET_ORIGINAL\n", encoding="utf-8")
        _st_t1 = am.export_to(_out_c, dry=False)
        _out_txt = (_out_c / "MEMORY.md").read_text(encoding="utf-8")
        check("export 不跟着 symlink 把 config.yaml 当记忆导出",
              _st_t1.get("failed", 0) >= 1 and _out_txt == "TARGET_ORIGINAL\n"
              and _cfg_txt.strip() not in _out_txt, (_st_t1, _out_txt[:40]))
        _lnk_t1.unlink()
        am.append_entry(_mem_c / "MEMORY.md", "私有层真条目2")

        # (t2) 非 UTF-8：read 必须非零退出 + 错误走 stderr（此前打印「[=] 空」且 rc=0）
        (_mem_c / "USER.md").write_bytes(b"\xff\xfe\x00broken")
        _rc_t2, _so_t2, _se_t2 = _cap(lambda: am.main(["read", "user"]))
        check("read 遇非 UTF-8 时非零退出且错误走 stderr",
              _rc_t2 != 0 and _se_t2.strip() != "" and "[=] 空" not in _so_t2,
              (_rc_t2, _so_t2[:30], _se_t2[:60]))

        # (t3) Windows 保留名 / 尾随点：字符白名单放得过，落盘却读不回来
        check("safe_segment 拒绝 con/NUL/foo.、放行 ok-id",
              (not am.safe_segment("con")) and (not am.safe_segment("NUL"))
              and (not am.safe_segment("foo.")) and am.safe_segment("ok-id"), None)
        _rc_t3a, _so_t3a, _se_t3a = _cap(
            lambda: am.main(["bind", str(_base_c), "--id", "foo."]))
        _sf_t3 = None
        _sf_t3_raised = False
        try:
            _sf_t3 = am.scope_file("key", "foo.")
        except OSError:
            _sf_t3_raised = True
        check("bind 拒绝尾随点 id，且 `--project foo.` 不再哈希成另一目录",
              _rc_t3a != 0 and _se_t3a.strip() != ""
              and not (_mem_c / "projects" / "foo").exists()
              and (_sf_t3_raised or (_sf_t3 is not None and Path(_sf_t3).parent.name != "foo")),
              (_rc_t3a, _sf_t3_raised, str(_sf_t3)))
        _src_t3 = _base_c / "src_con"
        (_src_t3 / "projects" / "con").mkdir(parents=True, exist_ok=True)
        (_src_t3 / "projects" / "con" / "KEY.md").write_text(
            "# KEY\n\n[t3con001] x\n", encoding="utf-8")
        _st_t3c = am.import_from(_src_t3, journal=False)
        check("import 拒绝 projects/con（Windows 设备名）",
              _st_t3c.get("failed", 0) >= 1
              and not (_mem_c / "projects" / "con").exists(), _st_t3c)

        # (t4) index.json 损坏：写操作必须非零退出，且不得按派生 id 另建项目目录
        _rc_t4b, _so_t4b, _se_t4b = _cap(
            lambda: am.main(["bind", str(_base_c), "--id", "boundid"]))
        check("前置：bind 一个真项目成功", _rc_t4b == 0, (_rc_t4b, _se_t4b[:60]))
        _before_t4 = sorted(p.name for p in (_mem_c / "projects").iterdir())
        (_mem_c / "projects" / "index.json").write_text("{corrupt", encoding="utf-8")
        _rc_t4, _so_t4, _se_t4 = _cap(
            lambda: am.main(["append", "key", "--project", "boundid", "--text", "x"]))
        _after_t4 = sorted(p.name for p in (_mem_c / "projects").iterdir())
        check("index.json 损坏时 append 非零退出、不派生新项目目录",
              _rc_t4 != 0 and _se_t4.strip() != "" and _after_t4 == _before_t4,
              (_rc_t4, _before_t4, _after_t4))
        (_mem_c / "projects" / "index.json").write_text(
            json.dumps({"projects": {"boundid": {"path": str(_base_c)}},
                        "ids": {"boundid": "boundid"}},
                       ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        # (t5) 只有表头的源文件 = 空来源：不得覆盖有内容的私有层，--force 才是逃生口
        _mem_txt = (_mem_c / "MEMORY.md").read_text(encoding="utf-8")
        _src_t5 = _base_c / "src_headonly"
        _src_t5.mkdir()
        (_src_t5 / "MEMORY.md").write_text("# MEMORY\n", encoding="utf-8")
        _st_t5 = am.import_from(_src_t5, journal=False)
        check("只有表头的源文件算空来源（不覆盖有内容的私有层）",
              _st_t5.get("copied", 0) == 0
              and (_mem_c / "MEMORY.md").read_text(encoding="utf-8") == _mem_txt, _st_t5)
        _st_t5f = am.import_from(_src_t5, journal=False, force=True)
        check("--force 是清空私有层的唯一逃生口",
              _st_t5f.get("copied", 0) == 1
              and (_mem_c / "MEMORY.md").read_text(encoding="utf-8").strip() == "# MEMORY",
              _st_t5f)

        # (t6) 两侧都只有表头时归档合并必须幂等（此前每轮多写一个换行、永不报跳过）
        (_mem_c / "MEMORY-archive.md").write_text(am.ARCHIVE_HEADER, encoding="utf-8")
        _src_t6 = _base_c / "src_arc"
        _src_t6.mkdir()
        (_src_t6 / "MEMORY-archive.md").write_text(am.ARCHIVE_HEADER, encoding="utf-8")
        _st_t6a = am.import_from(_src_t6, journal=False)
        _bytes_t6 = (_mem_c / "MEMORY-archive.md").read_bytes()
        _st_t6b = am.import_from(_src_t6, journal=False)
        check("空表头归档合并幂等（不每轮多写换行）",
              _st_t6b.get("copied", 0) == 0 and _st_t6b.get("skipped", 0) >= 1
              and (_mem_c / "MEMORY-archive.md").read_bytes() == _bytes_t6,
              (_st_t6a, _st_t6b))
        # 直接盯合并结果本身：两侧都只有表头时，输出必须与原文**逐字节**相同。
        # 只看 import 的 copied/skipped 抓不住这条——空来源守卫会替它兜住，
        # 于是「多写一个换行」这个缺陷在文件层看不见（变异 M6 实测 DULL）。
        _merged_t6 = am._merge_archive(am.ARCHIVE_HEADER, am.ARCHIVE_HEADER)
        check("空表头合并结果与原文逐字节相同",
              _merged_t6 == am.ARCHIVE_HEADER, repr(_merged_t6[-24:]))

        # (t7) 两侧都是 0 字节：export 不得每轮都报一次「写入」
        (_mem_c / "USER.md").write_bytes(b"")
        _out7 = _base_c / "out7"
        _out7.mkdir()
        _st_t7a = am.export_to(_out7, dry=False)
        _st_t7b = am.export_to(_out7, dry=False)
        check("第二次 export 全部跳过（0 字节文件不重复写）",
              _st_t7b.get("copied", 0) == 0 and _st_t7b.get("skipped", 0) >= 1,
              (_st_t7a, _st_t7b))

        # (t8) 墓碑损坏：import 必须计 failed 并拒绝写入，绝不把已删条目写回主轨
        am.append_entry(_mem_c / "MEMORY.md", "将被删除的条目T8")
        _e_t8 = [e for e in am.read_entries("memory") if "将被删除的条目T8" in e][0]
        check("前置：t8 删除成功", am.delete_entry("memory", am.entry_id(_e_t8)).get("ok") is True, None)
        (_mem_c / am.TOMBSTONE_FILE).write_text("{corrupt_tombstone", encoding="utf-8")
        _src_t8 = _base_c / "src_t8"
        _src_t8.mkdir()
        (_src_t8 / "MEMORY.md").write_text(_e_t8 + "\n", encoding="utf-8")
        _st_t8 = am.import_from(_src_t8, journal=False)
        check("墓碑损坏时 import 计失败且不把已删条目写回",
              _st_t8.get("failed", 0) >= 1
              and "将被删除的条目T8" not in " ".join(am.read_entries("memory")),
              _st_t8)

        # (t9) 前言只吃一行一级标题：Markdown 小标题与后续 `#` 行是内容，不是前言
        _e_t9 = am.split_entries("# MEMORY\n## 偏好\n# 永远使用 pytest\n")
        _e_t9b = am.split_entries("# 用户要求：回复简洁\n只有一行正文\n")
        check("前言不吃掉 Markdown 小标题/后续 # 行（否则误判为空来源）",
              len(_e_t9) == 1 and "## 偏好" in _e_t9[0] and "# 永远使用 pytest" in _e_t9[0]
              and len(_e_t9b) == 1 and "只有一行正文" in _e_t9b[0]
              and "## 偏好" not in am._entry_header("# MEMORY\n## 偏好\n# x\n"),
              (_e_t9, _e_t9b))

        # (t10) export 目标侧被预置链接：不得写到目标目录之外
        _out10 = _base_c / "out10"
        (_out10 / "projects").mkdir(parents=True)
        _outside10 = _base_c / "outside10"
        _outside10.mkdir()
        am.append_entry(_mem_c / "projects" / "p1" / "KEY.md", "导出越界探针")
        os.symlink(_outside10, _out10 / "projects" / "p1", target_is_directory=True)
        _st_t10 = am.export_to(_out10, dry=False)
        check("export 目标侧是链接时拒绝写入、目录外零文件",
              _st_t10.get("failed", 0) >= 1
              and not any(_outside10.rglob("*.md")), _st_t10)

        # (t11) daily/<保留名> 也必须是安全段（Win32 设备名）
        _src_t11 = _base_c / "src_daily_con"
        (_src_t11 / "daily").mkdir(parents=True)
        (_src_t11 / "daily" / "con.md").write_text("# D\n\n[t11aaaa1] x\n", encoding="utf-8")
        _st_t11 = am.import_from(_src_t11, journal=False)
        check("import 拒绝 daily/con.md（保留设备名）",
              _st_t11.get("failed", 0) >= 1
              and not (_mem_c / "daily" / "con.md").exists(), _st_t11)

        # (t12) 未绑定的裸名（含非法段名）不得静默哈希成 cwd 相对目录
        _rc_t12, _so_t12, _se_t12 = _cap(
            lambda: am.main(["append", "key", "--project", "con", "--text", "x"]))
        check("`--project con` 被拒（不哈希成另一目录）",
              _rc_t12 != 0 and _se_t12.strip() != "", (_rc_t12, _se_t12[:60]))

        # (t13) 坏索引 + inject --json：仍必须是合法 JSON（errors 非空）而非空 stdout
        (_mem_c / "projects" / "index.json").write_text("{corrupt", encoding="utf-8")
        _rc_t13, _so_t13, _se_t13 = _cap(lambda: am.main(["inject", "--json"]))
        try:
            _dat_t13 = json.loads(_so_t13)
        except Exception:
            _dat_t13 = None
        check("坏索引时 inject --json 仍输出合法 JSON 且退出非零",
              _dat_t13 is not None and bool(_dat_t13.get("errors")) and _rc_t13 != 0,
              (_rc_t13, _so_t13[:40], _se_t13[:60]))

        # (t14) 坏索引 + **路径形态**的 --project：裸名守卫挡不住，必须靠严格读索引中止。
        # 隔离理由：只测 `--project <裸名>` 时，坏索引退化成非严格读之后仍会被「裸名不是
        # 路径」拦住，变异 M4 实测 DULL —— 两个守卫互相遮住了。
        _before_t14 = sorted(p.name for p in (_mem_c / "projects").iterdir())
        _rc_t14, _so_t14, _se_t14 = _cap(
            lambda: am.main(["append", "key", "--project", str(_base_c), "--text", "x"]))
        _after_t14 = sorted(p.name for p in (_mem_c / "projects").iterdir())
        check("坏索引 + 路径参数时 append 仍非零退出（不派生 hash 目录写入）",
              _rc_t14 != 0 and _se_t14.strip() != "" and _after_t14 == _before_t14,
              (_rc_t14, _before_t14, _after_t14))
        (_mem_c / "projects" / "index.json").write_text(
            json.dumps({"projects": {"boundid": {"path": str(_base_c)}},
                        "ids": {"boundid": "boundid"}},
                       ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    finally:
        am.memory_dir = _md_orig_c

    shutil.rmtree(tmp, ignore_errors=True)
    failed = [r for r in RESULTS if not r[1]]
    print()
    print(f"=== {len(RESULTS) - len(failed)}/{len(RESULTS)} 通过 ===")
    if failed:
        for name, _ok, detail in failed:
            print(f"  FAIL: {name}  {detail}")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
