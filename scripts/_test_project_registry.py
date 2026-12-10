#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
_test_project_registry.py — 项目登记库回归（含「自动登记」这条最难测的路径）
================================================================================

为什么不能只测 `register_event` 本身
------------------------------------
用户要的是「**每次调用 auto-skills 就自动登记**」。这句话的质量全在「自动」两个字上：
函数自己有 26 项断言全绿，但只要 `auto_router` / `nm_register` 里那行钩子写错位置、
或钩子把 stdout 弄脏、或钩子抛异常把 claim 带崩，功能照样等于没有。
所以本用例的重点是**从真实 CLI 入口进去**，再从登记库里看到事件：

  T5/T6 走子进程跑 `nm_register.py claim/done` 与 `auto_router.py route`，
  断言事件真的落到登记库、且 route 的 stdout 仍然是一个可 `json.loads` 的 JSON 文档。

三条只有本用例才守得住的约束
----------------------------
1. **不污染真实登记库**（T13）。`.evolution/registry/` 是要推到 GitHub 私有库的，
   漏了隔离就等于给跨端共享的索引里塞一个假项目，别的机器会照它去接手。
   所以除了「临时目录里有」的正向断言，还要有「真实目录里没有」的**负向断言**。
2. **钩子失败不能带崩主流程**（T11）。登记是附赠品：claim 必须先成功。
3. **stdout 是契约**（T6）。`route` 的 stdout 被调用方 `json.loads`；登记钩子
   只要多 print 一行，调用方立刻崩，而本机看起来「一切正常」。

跑法
----
    python scripts/_test_project_registry.py          # 全绿 exit=0
    python scripts/_test_project_registry.py --keep   # 保留临时目录便于查看产物
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

from _test_isolation import isolate_database, isolate_journal, isolate_registry  # noqa: E402

# 真实登记库的位置：它是要上云的，绝不能被本用例写入
REAL_REGISTRY = SKILL_ROOT / ".evolution" / "registry"
PROBE = "registry-probe-%s" % uuid.uuid4().hex[:10]

FAILS = []
CHECKS = 0


def ck(name, cond, detail=""):
    global CHECKS
    CHECKS += 1
    print("  [%s] %s%s" % ("OK" if cond else "FAIL", name,
                           "" if cond else ("   <- %s" % (detail,))))
    if not cond:
        FAILS.append(name)


def section(title):
    print("\n%s" % title)


def _real_probe_count():
    """真实登记库里 PROBE 出现的次数（本用例跑完必须与跑之前相同）。"""
    if not REAL_REGISTRY.exists():
        return 0
    n = 0
    for p in REAL_REGISTRY.rglob("*"):
        if not p.is_file() or p.suffix not in (".jsonl", ".json", ".md", ".log"):
            continue
        try:
            n += p.read_text(encoding="utf-8", errors="replace").count(PROBE)
        except Exception:
            pass
    return n


def _sub(args, cwd, env_extra=None):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable] + args, cwd=str(cwd), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", timeout=180,
    )


def _git(args, cwd):
    return subprocess.run(["git"] + args, cwd=str(cwd),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, encoding="utf-8", errors="replace", timeout=60)


def main():
    keep = "--keep" in sys.argv

    # 三套隔离都上：登记库（本次主角）+ 落库 + 操作日志。
    # 少任何一套，本用例都会往"要跨端同步"的地方写东西。
    reg_dir = isolate_registry("registrytest")
    isolate_database("registrytest")
    isolate_journal("registrytest")

    import project_registry as pr

    tmp = Path(tempfile.mkdtemp(prefix="registry-test-"))
    proj = tmp / "shop-app"
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "README.md").write_text(
        "# 点餐系统\n\n门店点餐与后厨联动的小系统。\n\n## 模块划分\n\n## 部署方式\n",
        encoding="utf-8")
    (proj / "package.json").write_text(
        json.dumps({"name": "shop-app", "description": "点餐与后厨联动"},
                   ensure_ascii=False), encoding="utf-8")

    real_before = _real_probe_count()
    print("isolated registry : %s" % reg_dir)
    print("isolated project  : %s" % proj)
    print("probe             : %s" % PROBE)

    try:
        # ------------------------------------------------------------------ #
        section("[T1] 落点与开关")
        ck("registry_dir 指向临时目录", str(pr.registry_dir()) == str(reg_dir),
           pr.registry_dir())
        ck("生产配置未被改动（is_enabled 默认真）", pr.is_enabled() is True)
        ck("真实登记库路径未被重定向到临时的",
           str(pr.registry_dir()) != str(REAL_REGISTRY))

        # ------------------------------------------------------------------ #
        section("[T2] hook_route：静默且真正落盘")
        import io
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ok = pr.hook_route("更新 README 安装说明", {"task_tier": "FAST_PATH",
                                                    "mode": "auto"}, actor="t2",
                               project_dir=str(proj))
        ck("hook_route 返回 True", ok is True)
        ck("hook_route 不往 stdout 写任何东西", buf.getvalue() == "",
           repr(buf.getvalue()[:120]))
        dirs = pr._all_project_dirs()
        ck("登记出 1 个项目", len(dirs) == 1, dirs)
        pdir = dirs[0]
        evs = pr._events_of(pdir)
        ck("有 route 事件", any(e.get("stage") == "route" for e in evs), evs)
        ck("route 事件记了档位", any((e.get("route") or {}).get("task_tier") == "FAST_PATH"
                                    for e in evs), evs)
        pj = pr._load_project_json(pdir)
        ck("project.json 带机器指纹", bool((pj.get("hosts") or [])), pj.get("hosts"))
        ck("project.json 记住项目路径", str(proj) in (pj.get("paths") or []), pj.get("paths"))

        # ------------------------------------------------------------------ #
        section("[T3] 认领三种结局都要记（成功/被占/冲突）")
        base = {"task_id": "T-SHOP-1"}
        ck("成功", pr.hook_claim(proj, dict(base, success=True, status="IN_PROGRESS"),
                                "做首页", "CODE", files="a.py,b.py", ttl_minutes=45))
        ck("被他人占用", pr.hook_claim(
            proj, dict(base, success=False, status="BLOCKED_BY_OTHER_AGENT", holder="NM-X"),
            "做首页", "CODE"))
        ck("文件冲突", pr.hook_claim(
            proj, dict(base, success=False, status="FILE_CONFLICT"),
            "做首页", "CODE"))
        evs = pr._events_of(pdir)
        claims = [e for e in evs if e.get("stage") == "claim"]
        forms = [(e.get("nm") or {}).get("status") for e in claims]
        ck("三条 claim 事件", len(claims) == 3, forms)
        ck("status 三种都留了", set(forms) == {"IN_PROGRESS", "BLOCKED_BY_OTHER_AGENT",
                                              "FILE_CONFLICT"}, forms)
        ck("被占用那条记下了持有者",
           any((e.get("nm") or {}).get("holder") == "NM-X" for e in claims), claims)
        ck("成功那条记了文件与租约",
           any((e.get("nm") or {}).get("files") == ["a.py", "b.py"]
               and (e.get("nm") or {}).get("ttl_minutes") == 45 for e in claims), claims)

        # ------------------------------------------------------------------ #
        section("[T4] done / release")
        ck("done 落盘", pr.hook_done(proj, "T-SHOP-1", "首页完成", files="a.py",
                                     skills="ns", tools="t"))
        ck("release 落盘", pr.hook_release(proj, "T-SHOP-2", PROBE))
        evs = pr._events_of(pdir)
        ck("有 done 事件", any(e.get("stage") == "done" for e in evs))
        ck("有 release 事件", any(e.get("stage") == "release" for e in evs))

        # ------------------------------------------------------------------ #
        section("[T5] 真实 CLI：nm_register claim/done 自动登记")
        # 用 --root 把 agent_word 也钉在临时目录，避免碰本仓库台账
        r = _sub([str(SCRIPT_DIR / "nm_register.py"), "claim", "--root", str(proj),
                  "--task", "CLI 自动登记验证", "--task-id", "T-CLI-1",
                  "--client", "CODE", "--files", "c.py"], cwd=proj)
        ck("claim CLI 退出码 0", r.returncode == 0, r.stdout[-400:] + r.stderr[-400:])
        ck("agent_word 落在临时项目里", (proj / "agent_word").exists(),
           str(proj / "agent_word"))
        evs = pr._events_of(pdir)
        cli_claims = [e for e in evs if e.get("stage") == "claim"
                      and (e.get("nm") or {}).get("task_id") == "T-CLI-1"]
        ck("CLI claim 被自动登记", len(cli_claims) == 1, len(cli_claims))
        ck("CLI claim 判为成功",
           cli_claims and cli_claims[0].get("result") == "success",
           cli_claims[0].get("result") if cli_claims else None)

        # done 必须带 claim 输出里的 lease_id：client 只是标签，不能证明持有权。
        # （这条断言在 main 上原本是红的——租约上线后测试仍按旧 CLI 调用，属守卫失真。）
        _m = re.search(r"lease=([0-9A-Za-z._\-]+)", (r.stdout or "") + (r.stderr or ""))
        lease = _m.group(1) if _m else ""
        ck("claim 输出 lease_id", bool(lease), (r.stdout or "")[-200:])
        r2 = _sub([str(SCRIPT_DIR / "nm_register.py"), "done", "--root", str(proj),
                   "--task-id", "T-CLI-1", "--changes", "改首页", "--files", "c.py",
                   "--lease", lease],
                  cwd=proj)
        ck("done CLI 退出码 0", r2.returncode == 0, r2.stdout[-400:] + r2.stderr[-400:])
        evs = pr._events_of(pdir)
        ck("CLI done 被自动登记",
           any(e.get("stage") == "done"
               and (e.get("nm") or {}).get("task_id") == "T-CLI-1" for e in evs))

        # 第二次 claim 同一任务必须被拒 → 登记库里要留下「被占」这一条
        r3 = _sub([str(SCRIPT_DIR / "nm_register.py"), "claim", "--root", str(proj),
                   "--task", "抢同一个任务", "--task-id", "T-CLI-2", "--client", "CUR"],
                  cwd=proj)
        ck("第一次抢 T-CLI-2 成功", r3.returncode == 0, r3.stderr[-300:])
        r4 = _sub([str(SCRIPT_DIR / "nm_register.py"), "claim", "--root", str(proj),
                   "--task", "抢同一个任务", "--task-id", "T-CLI-2", "--client", "DS"],
                  cwd=proj)
        ck("第二次抢 T-CLI-2 被拒（退出码 1）", r4.returncode == 1, r4.stdout[-300:])
        evs = pr._events_of(pdir)
        blocked = [e for e in evs if e.get("stage") == "claim"
                   and (e.get("nm") or {}).get("task_id") == "T-CLI-2"
                   and e.get("result") == "blocked_by_other_agent"]
        ck("被拒绝的那次也进了登记库", len(blocked) == 1, len(blocked))

        # ------------------------------------------------------------------ #
        section("[T6] 真实 CLI：auto_router route 的 stdout 仍是纯 JSON")
        r5 = _sub([str(SCRIPT_DIR / "auto_router.py"), "route",
                   "更新 README 的安装说明"], cwd=proj)
        ck("route 退出码 0", r5.returncode == 0, r5.stderr[-500:])
        parsed = None
        try:
            parsed = json.loads(r5.stdout)
        except Exception as e:
            ck("stdout 可被 json.loads 解析", False, "%s | stdout 前 200 字符: %r" % (
                e, r5.stdout[:200]))
        if parsed is not None:
            ck("stdout 是单个 JSON 对象且含档位",
               isinstance(parsed, dict) and ("task_tier" in parsed or "pipeline" in parsed),
               list(parsed.keys())[:8])
        evs = pr._events_of(pdir)
        route_evs = [e for e in evs if e.get("stage") == "route"]
        ck("route 事件数量增加（CLI 也自动登记）", len(route_evs) >= 2, len(route_evs))
        # 口径已改（T22 的由来）：route 事件只记结构化摘要，不记用户原话。
        # 这里双向断言——摘要该有的（qlen）在，原话该没有的不在；只测前者会把
        # 「摘要写了但顺手把原话也存了一份」当成通过。
        ck("CLI route 事件记的是摘要（含 qlen）",
           any("qlen=" in str(e.get("task", "")) for e in route_evs), route_evs[-1:])
        ck("CLI route 事件不记任务原话",
           not any("安装说明" in str(e.get("task", "")) for e in route_evs), route_evs[-1:])

        # ------------------------------------------------------------------ #
        section("[T7] 模糊名/别名：不同叫法都能搜到")
        ck("登记别名", pr.register_event("note", project_dir=str(proj), note=PROBE,
                                        aliases=["点餐", "order-food"]))
        for q in ("点餐", "order-food", "shop-app", str(proj)):
            rows = pr.find_projects(q)
            ck("检索命中: %s" % q, bool(rows) and rows[0]["pid"] == pdir.name, rows[:1])
        ck("检索不存在的词返回空", pr.find_projects("完全没有这个项目哈哈哈") == [])
        ck("find 结果带 profile 路径",
           str(pr.find_projects("点餐")[0]["profile"]).endswith("profile.md"))

        # ------------------------------------------------------------------ #
        section("[T8] 跨机合并：同一个 git 仓库在别处克隆应落到同一个 pid")
        a = pr.pid_of(pr.identity_of({"remote_normalized": "github.com/o/r"}))
        b = pr.pid_of(pr.identity_of({"remote_normalized": "github.com/o/r"}))
        ck("同远端 → 同 pid（名字不同也不分裂）", a[0] == b[0], (a, b))
        c1 = pr.pid_of(pr.identity_of({"top": "D:\\x\\p"}))
        c2 = pr.pid_of(pr.identity_of({"top": "D:\\y\\p"}))
        ck("无远端 → 按路径分开（不同项目不合并）", c1[0] != c2[0], (c1, c2))
        ck("https 与 ssh 归一到同一身份",
           pr.normalize_remote("https://github.com/O/R.git")
           == pr.normalize_remote("git@github.com:O/R.git"),
           (pr.normalize_remote("https://github.com/O/R.git"),
            pr.normalize_remote("git@github.com:O/R.git")))

        # ------------------------------------------------------------------ #
        section("[T9] 重建：视图可丢，事实不丢")
        before = pr._merge_facts(pdir)
        # 故意把派生物写坏（模拟 git 合并搞乱）
        (pdir / "project.json").write_text('{"broken": true}', encoding="utf-8")
        (pdir / "profile.md").unlink()
        st = pr.rebuild()
        after = pr._merge_facts(pdir)
        ck("rebuild 报 1 个项目", st.get("projects") == 1, st)
        ck("名字与别名集合不丢",
           (set(before["names"]) | set(before["aliases"]))
           <= (set(after["names"]) | set(after["aliases"])),
           (before["names"], before["aliases"], after["names"], after["aliases"]))
        ck("profile.md 重新生成", (pdir / "profile.md").exists())
        ck("rebuild 后仍能检索", bool(pr.find_projects("点餐")))
        ck("summary.md 生成",
           (Path(pr.registry_dir()) / "index" / "summary.md").exists())
        prof = (pdir / "profile.md").read_text(encoding="utf-8")
        ck("profile 写明接手要查 nm-skills 看板", "nm_register.py board" in prof)

        # ------------------------------------------------------------------ #
        section("[T10] 推送回执：只回填一次，且写进 profile")
        r1 = pr.flush_push(repo="https://github.com/example/skills-private.git",
                           branch="main", commit="deadbee")
        ck("首次回填 1 个项目", r1.get("pushed_projects") == 1, r1)
        r2 = pr.flush_push(repo="https://github.com/example/skills-private.git",
                           branch="main", commit="deadbee")
        ck("再次回填 0（水位生效）", r2.get("pushed_projects") == 0, r2)
        prof = (pdir / "profile.md").read_text(encoding="utf-8")
        ck("profile 显示推到了哪个库", "skills-private" in prof, prof[:600])
        ck("profile 显示 commit", "deadbee" in prof)
        ck("push 事件带仓库与提交",
           any((e.get("pushed") or {}).get("commit") == "deadbee"
               for e in pr._events_of(pdir)))

        # ------------------------------------------------------------------ #
        section("[T10b] 端到端身份合并：同一 git 远端的两个克隆、两个叫法 → 一个项目")
        # 纯函数断言（上面）只能证明 pid_of 不掺名字。真正要守的是「两次登记之后
        # 目录只有一个」——这一条才挡得住「有人日后又把 slug 拼回 pid」。
        before_n = len(pr._all_project_dirs())
        repo_a = tmp / "clone-one"
        repo_b = tmp / "clone-two"
        for d in (repo_a, repo_b):
            d.mkdir(parents=True, exist_ok=True)
            _git(["init", "-q"], d)
            _git(["remote", "add", "origin",
                  "https://github.com/yang-team/shop-app.git"], d)
        ok1 = pr.register_event("note", project_dir=str(repo_a),
                                name="点餐系统", note=PROBE)
        ok2 = pr.register_event("note", project_dir=str(repo_b),
                                name="order-food-agent-version", note=PROBE)
        ck("两个克隆都登记成功", bool(ok1 and ok2), (ok1, ok2))
        ck("同一远端只多出一个项目目录（名字不同不分裂）",
           len(pr._all_project_dirs()) == before_n + 1,
           [str(x) for x in pr._all_project_dirs()])
        merged_names = []
        for d in pr._all_project_dirs():
            merged_names.extend(pr._load_project_json(d).get("names") or [])
        ck("两个叫法进了同一个项目",
           {"点餐系统", "order-food-agent-version"} <= set(merged_names), merged_names)

        # ------------------------------------------------------------------ #
        section("[T11] 钩子必须永不抛出（登记失败不能带崩 claim）")
        orig = pr.register_event

        def _boom(*a, **k):
            raise RuntimeError("simulated registry failure")

        pr.register_event = _boom
        try:
            ck("hook_route 吞掉异常并返回 False",
               pr.hook_route("x", {"task_tier": "FAST_PATH"}) is False)
            ck("hook_claim 吞掉异常并返回 False",
               pr.hook_claim(proj, {"success": True, "task_id": "T-X"}, "t", "CODE") is False)
            ck("hook_done 吞掉异常并返回 False",
               pr.hook_done(proj, "T-X", "c") is False)
            ck("hook_release 吞掉异常并返回 False",
               pr.hook_release(proj, "T-X", "r") is False)
        finally:
            pr.register_event = orig

        # 真实 CLI 里：登记库整体不可写时，claim 仍必须成功
        #
        # 制造失败的方式必须是「父路径是普通文件」：Windows 上 chmod 对目录基本无效，
        # 而把 registry 指到一个「父级是文件」的路径，mkdir(parents=True) 必抛
        # NotADirectoryError —— 这是唯一跨平台、且不破坏已有隔离数据的确定性失败。
        blocker = tmp / "blocked-root"
        blocker.write_text("x", encoding="utf-8")
        old_reg = os.environ.get(pr.REGISTRY_DIR_ENV)
        os.environ[pr.REGISTRY_DIR_ENV] = str(blocker / "registry")
        try:
            r6 = _sub([str(SCRIPT_DIR / "nm_register.py"), "claim", "--root", str(proj),
                       "--task", "登记库坏掉时的认领", "--task-id", "T-CLI-3",
                       "--client", "CODE"], cwd=proj)
            ck("登记库不可写时 claim 仍成功（exit=0）", r6.returncode == 0,
               r6.stdout[-300:] + r6.stderr[-300:])
            ck("构造的写失败确实失败（登记库没被建出来）",
               not (blocker / "registry").exists())
        finally:
            if old_reg is None:
                os.environ.pop(pr.REGISTRY_DIR_ENV, None)
            else:
                os.environ[pr.REGISTRY_DIR_ENV] = old_reg

        # ------------------------------------------------------------------ #
        section("[T12] 停用开关")
        os.environ["AUTO_SKILLS_REGISTRY_DISABLE"] = "1"
        try:
            n0 = len(pr._events_of(pdir))
            ck("停用后 register_event 返回 False",
               pr.register_event("note", project_dir=str(proj), note="should-not-write") is False)
            n1 = len(pr._events_of(pdir))
            ck("停用后事件数不变", n0 == n1, (n0, n1))
        finally:
            os.environ.pop("AUTO_SKILLS_REGISTRY_DISABLE", None)

        # ------------------------------------------------------------------ #
        section("[T13] 真实登记库零污染（这条才是「要上云的库」的闸门）")
        real_after = _real_probe_count()
        ck("真实 .evolution/registry 未被写入 PROBE", real_after == real_before,
           "%d → %d" % (real_before, real_after))

        # 除了「数探针」，还要「数名字」：PROBE 只出现在少数事件里，若钩子把项目名
        # 写进真实库的 index/profile，探针计数是查不出来的（本项目踩过同类假绿）。
        real_leak = []
        if REAL_REGISTRY.exists():
            for p in REAL_REGISTRY.rglob("*"):
                if not p.is_file():
                    continue
                text = ""
                if p.suffix in (".jsonl", ".json", ".md", ".log"):
                    try:
                        text = p.read_text(encoding="utf-8", errors="replace")
                    except Exception:
                        text = ""
                if "shop-app" in text or "shop-app" in p.name:
                    real_leak.append(str(p))
        ck("真实库没有任何属于本用例的项目痕迹", real_leak == [], real_leak[:3])

        all_dirs = pr._all_project_dirs()
        ck("每个项目目录都落在隔离根目录下",
           bool(all_dirs) and all(str(d).startswith(str(reg_dir)) for d in all_dirs),
           [str(d) for d in all_dirs][:3])

        # ------------------------------------------------------------------ #
        section("[T14] doctor：失败留痕必须让它变红，清干净后必须恢复")
        ok, msgs = pr.doctor()
        for m in msgs:
            print("      " + m)
        ck("有失败留痕时 doctor 变红（否则静默失败永远没人知道）",
           ok is False and any("登记失败" in m for m in msgs), msgs)
        err_log = Path(pr.registry_dir()) / (".errors-%s.log" % pr.host_key())
        if err_log.exists():
            err_log.write_text("", encoding="utf-8")
        ok2, msgs2 = pr.doctor()
        ck("清空失败留痕后 doctor 通过", ok2,
           [m for m in msgs2 if m.startswith("[FAIL]")])
        # ------------------------------------------------------------------ #
        section("[T15] 凭据遮蔽：origin 里的 token / 任务原话里的 sk- 都不许落盘")
        leak_proj = tmp / "leak-proj"
        leak_proj.mkdir(parents=True, exist_ok=True)
        _git(["init", "-q"], leak_proj)
        _git(["remote", "add", "origin",
              "https://me:ghp_LEAKLEAKLEAK1234@github.com/o/leak.git"], leak_proj)
        pr.register_event("note", project_dir=str(leak_proj), note=PROBE,
                          # 假令牌在运行时拼出来：源码里写完整的 `sk-…` 会被
                          # pre-commit 的隐私检查拦下（它分不清测试夹具与真凭据）。
                          task="把 %s 换掉" % ("sk-" + "ABCDEFGH12345678"))
        hits = []
        for p in Path(pr.registry_dir()).rglob("*"):
            if not p.is_file() or p.suffix not in (".jsonl", ".json", ".md"):
                continue
            t = p.read_text(encoding="utf-8", errors="replace")
            for needle in ("ghp_LEAK", "sk-ABCDEF"):
                if needle in t:
                    hits.append((p.name, needle))
        ck("git 远端里的 token 未落盘", not [h for h in hits if h[1] == "ghp_LEAK"], hits[:3])
        ck("任务原话里的 sk- 已遮蔽", not [h for h in hits if h[1] == "sk-ABCDEF"], hits[:3])
        leak_pj = pr._load_project_json(
            pr.project_dir_of(*pr.pid_of(pr.identity_of(pr.detect_project(str(leak_proj))))))
        ck("远端仍被记下（只是剥了凭据）",
           "github.com/o/leak" in str((leak_pj.get("repo") or {}).get("remote", "")),
           leak_pj.get("repo"))

        # ------------------------------------------------------------------ #
        section("[T16] 路径越权：非法 pid 一律拒绝，绝不写到库外")
        ck("_find_pdir('../..') 返回 None", pr._find_pdir("../..") is None)
        ck("_find_pdir('') 返回 None", pr._find_pdir("") is None)
        r7 = _sub([str(SCRIPT_DIR / "project_registry.py"), "show", "--pid", "../.."],
                  cwd=tmp)
        ck("show --pid ../.. 退出码 1（拒绝而不是写到库外）", r7.returncode == 1,
           r7.stdout[-200:])
        outside = Path(pr.registry_dir()).parent / "profile.md"
        ck("库外未被写出 profile.md", not outside.exists(), str(outside))

        # ------------------------------------------------------------------ #
        section("[T17] 别名索引不随事件数增长，且不把绝对路径当别名")
        stable = tmp / "stable-proj"
        stable.mkdir(parents=True, exist_ok=True)
        (stable / "README.md").write_text("# 稳定项目\n\n验证别名去重。\n", encoding="utf-8")
        for i in range(5):
            pr.register_event("note", project_dir=str(stable), note="n%d" % i,
                              aliases=["稳定别名"])
        idx_p = Path(pr.registry_dir()) / "index" / ("aliases-%s.jsonl" % pr.host_key())
        id_lines = [json.loads(x) for x in idx_p.read_text(encoding="utf-8").splitlines()
                    if x.strip()]
        same = [x for x in id_lines if x.get("alias") == "稳定别名"]
        ck("同一别名只写一次（5 次事件）", len(same) == 1, len(same))
        pathish = [x for x in id_lines
                   if str(x.get("alias", "")).startswith(("C:\\", "D:\\", "/"))]
        ck("没有把绝对路径写成别名", not pathish, pathish[:2])

        # ------------------------------------------------------------------ #
        section("[T18] 事件流尾部半行不会粘住下一条事件")
        half = tmp / "half-line-proj"
        half.mkdir(parents=True, exist_ok=True)
        pr.register_event("note", project_dir=str(half), note="first")
        h_info = pr.detect_project(str(half))
        hdir = pr.project_dir_of(*pr.pid_of(pr.identity_of(h_info)))
        h_ev = hdir / ("events-%s.jsonl" % pr.host_key())
        h_ev.write_text('{"v":1,"stage":"claim"', encoding="utf-8")   # 无换行的半行
        pr.register_event("note", project_dir=str(half), note="after-truncation")
        parsed = []
        for ln in pr._tail_lines(h_ev, 10):
            try:
                parsed.append(json.loads(ln))
            except Exception:
                pass
        ck("截断后写入的新事件仍可解析",
           any(e.get("note") == "after-truncation" for e in parsed), parsed[-1:])

        # ------------------------------------------------------------------ #
        section("[T19] 推送回执不产生鬼项目（项目目录被删后仍记在原 pid）")
        ghost = tmp / "ghost-proj"
        ghost.mkdir(parents=True, exist_ok=True)
        pr.register_event("note", project_dir=str(ghost), note="before-move")
        g_pid, g_shard = pr.pid_of(pr.identity_of(pr.detect_project(str(ghost))))
        n_before = len(pr._all_project_dirs())
        shutil.rmtree(str(ghost))          # 模拟项目被搬家/删除
        pr.flush_push(repo="https://github.com/o/priv.git", commit="c0ffee", branch="main")
        ck("项目目录数不变（没有鬼项目）",
           len(pr._all_project_dirs()) == n_before,
           (n_before, len(pr._all_project_dirs())))
        g_pushed = [e for e in pr._events_of(pr.project_dir_of(g_pid, g_shard))
                    if e.get("stage") == "push"]
        ck("回执记在原 pid 上", bool(g_pushed), g_pushed)

        # ------------------------------------------------------------------ #
        section("[T20] rebuild 读全量事件；推送回执不越过暂存时刻")
        many = tmp / "many-proj"
        many.mkdir(parents=True, exist_ok=True)
        pr.register_event("note", project_dir=str(many), name="早期名字", note="first")
        m_pid, m_shard = pr.pid_of(pr.identity_of(pr.detect_project(str(many))))
        for i in range(210):        # 越过 _events_of 的 200 条尾部窗口
            pr.register_event("note", project_dir=str(many), note="n%d" % i)
        pr.rebuild()
        pj_many = pr._load_project_json(pr.project_dir_of(m_pid, m_shard))
        ck("210 条事件后 rebuild 仍保留首条时间",
           bool(pj_many.get("first_at")), pj_many.get("first_at"))
        ck("210 条事件后 rebuild 仍保留早期名字",
           "早期名字" in (pj_many.get("names") or []), pj_many.get("names"))
        mdir = pr.project_dir_of(m_pid, m_shard)
        n_push_before = len([e for e in pr._events_of(mdir, full=True)
                             if e.get("stage") == "push"])
        pr.flush_push(repo="https://github.com/o/p.git", commit="aaaa",
                      until="2000-01-01T00:00:00+08:00")
        n_push_after = len([e for e in pr._events_of(mdir, full=True)
                            if e.get("stage") == "push"])
        ck("截止时刻早于全部事件时不回填回执（不虚报已推送）",
           n_push_after == n_push_before, (n_push_before, n_push_after))

        # ------------------------------------------------------------------ #
        section("[T21] 手工作用不被自动摘录覆盖（渲染层）")
        # 背景：project.json 的写入侧早就护住了 manual（prev_src != manual 时不覆盖），
        # 但渲染侧原来按「最后一条非空 purpose 胜出」取值——而 route/claim/done 每条
        # 事件都会带上 detect_project 从 README 摘出来的 auto purpose。结果是用户用
        # `event --purpose` 写的一句话被摘录残句盖掉，且摘录常停在「……面临混乱：」
        # 这种没写完的冒号上（真实库里实测 106 字符截断）。
        man = tmp / "purpose-manual"
        man.mkdir(parents=True, exist_ok=True)
        pr.register_event("note", project_dir=str(man), name="手工作用项目",
                          purpose="手工写的一句完整作用。")
        auto_line = "自动摘录的残句："
        (man / "README.md").write_text("# 手工作用项目\n\n%s\n" % auto_line, encoding="utf-8")
        pr.register_event("route", project_dir=str(man), actor="auto_router")
        man_pid, man_shard = pr.pid_of(pr.identity_of(pr.detect_project(str(man))))
        pr.rebuild()
        man_prof = (pr.project_dir_of(man_pid, man_shard) / "profile.md").read_text(encoding="utf-8")
        ck("手工作用留在 profile 上", "手工写的一句完整作用。" in man_prof, man_prof[:400])
        ck("自动摘录没有盖掉手工作用", auto_line not in man_prof, man_prof[:400])

        # 反面：没有任何手工作用时，自动摘录仍要能显示（修法不能把自动来源一起冻死）
        only_auto = tmp / "purpose-auto-only"
        only_auto.mkdir(parents=True, exist_ok=True)
        (only_auto / "README.md").write_text("# 纯自动项目\n\n自动识别出来的作用：\n",
                                            encoding="utf-8")
        pr.register_event("route", project_dir=str(only_auto), actor="auto_router")
        pr.rebuild()
        a_pid, a_shard = pr.pid_of(pr.identity_of(pr.detect_project(str(only_auto))))
        a_prof = (pr.project_dir_of(a_pid, a_shard) / "profile.md").read_text(encoding="utf-8")
        ck("没有手工作用时仍显示自动摘录（未被冻结）",
           "自动识别出来的作用：" in a_prof, a_prof[:400])

        # ------------------------------------------------------------------ #
        section("[T22] route 只记摘要，不记用户原话（与 skill_usage 同口径）")
        # 背景：registry/ 整棵树都会推上用户自己的私有库，而 hook_route 原来把整条
        # query 当 task 存下去 —— profile.md 里就这么原样躺着用户说的那句话；同一件
        # 事在 skill_usage.py 里只记 query_len。两处口径不一致，等于把泄漏挪了个地方。
        priv = tmp / "route-privacy"
        priv.mkdir(parents=True, exist_ok=True)
        secret_q = "帮我给私钥口令写一份说明并核对时间线"
        pr.hook_route(secret_q, {"task_tier": "FULL_SDLC",
                                 "token_saving_mode": "full"}, actor="auto_router",
                      project_dir=str(priv))
        priv_pid, priv_shard = pr.pid_of(pr.identity_of(pr.detect_project(str(priv))))
        pdir_priv = pr.project_dir_of(priv_pid, priv_shard)
        priv_prof = (pdir_priv / "profile.md").read_text(encoding="utf-8")
        route_evs = [e for e in pr._events_of(pdir_priv, full=True)
                     if e.get("stage") == "route"]
        ck("route 事件不落用户原话",
           bool(route_evs) and all(secret_q not in json.dumps(e, ensure_ascii=False)
                                   for e in route_evs),
           [e.get("task") for e in route_evs])
        ck("摘要里保留了可审计的 qlen",
           any(("qlen=%d" % len(secret_q)) in str(e.get("task") or "") for e in route_evs),
           [e.get("task") for e in route_evs])
        ck("profile 时间线上也没有原话", secret_q not in priv_prof, priv_prof[:400])

        # ------------------------------------------------------------------ #
        section("[T23] summary 的截断必须看得见（不许留半截词）")
        # 背景：`purpose[:60]` 硬切会让索引里出现 `…名下仓库的元`，读者会当成事实缺口。
        long_purpose = "这是一句刻意写得很长的作用说明" * 8
        sm = pr.render_summary([{
            "pid": "deadbeef", "names": ["长作用项目"], "paths": ["/tmp/x"],
            "purpose": long_purpose, "stages": {"note": 1},
            "last_at": "2026-01-01T00:00:00+08:00"}])
        row = [l for l in sm.splitlines() if "长作用项目" in l]
        ck("截断后的作用单元格带省略号", bool(row) and "…" in row[0], row)
        cell = (row[0].split("|")[3].strip() if row else "")
        ck("截断后长度不超过 60+省略号", bool(row) and len(cell) <= 61, (len(cell), cell))
        ck("截断点不再是原串的第 60 个字（回退过边界或硬切带标记）",
           bool(row) and cell != long_purpose[:60], cell)

        # ------------------------------------------------------------------ #
        section("[T24] purpose_source 进事件流：快照写坏也能认出手工值")
        # 背景：来源原来只存 project.json。那份快照一旦被合并冲突/旧版本写坏，
        # 手工作用就再也认不出来，自动摘录立刻反超（这正是「作用行变残句」的路径）。
        src = tmp / "purpose-source"
        src.mkdir(parents=True, exist_ok=True)
        pr.register_event("note", project_dir=str(src), name="来源项目",
                          purpose="手工作用：从事件流恢复。")
        pr.register_event("note", project_dir=str(src), note="一条没有 purpose 的普通事件")
        s_pid, s_shard = pr.pid_of(pr.identity_of(pr.detect_project(str(src))))
        sdir = pr.project_dir_of(s_pid, s_shard)
        man_evs = [e for e in pr._events_of(sdir, full=True)
                   if str(e.get("purpose_source") or "") == "manual"]
        ck("手工事件带 purpose_source=manual", bool(man_evs),
           [e.get("purpose_source") for e in pr._events_of(sdir, full=True)])
        auto_evs = [e for e in pr._events_of(sdir, full=True)
                    if str(e.get("purpose_source") or "") == "auto"]
        ck("同一项目里自动事件标 auto（来源分得开）", bool(auto_evs),
           [e.get("purpose_source") for e in pr._events_of(sdir, full=True)])
        # 模拟快照被写坏：purpose 改成自动摘录文本，且 purpose_source 整个丢失
        pj_p = sdir / "project.json"
        broken = json.loads(pj_p.read_text(encoding="utf-8"))
        broken["purpose"] = "被写坏的自动摘录"
        broken.pop("purpose_source", None)
        pj_p.write_text(json.dumps(broken, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
        f = pr._merge_facts(sdir)
        ck("快照丢失来源后仍从事件流认出手工作用",
           f["purpose"] == "手工作用：从事件流恢复。", f["purpose"])

        # ------------------------------------------------------------------ #
        section("[T25] 脱敏不能误伤任务号（TASK- 里的 SK- 不是凭据）")
        # 背景：`sk-[A-Za-z0-9_-]{8,}` 带 re.I 且没有前导边界，于是
        # `TASK-2026-12-01T09:14:02` 从 `SK-` 起被整段遮成 `TA***`，
        # 实测吃掉 66 条事件的任务号，可追溯性归零。
        ck("TASK- 任务号原样保留",
           pr._redact("TASK-2026-12-01T09:14:02") == "TASK-2026-12-01T09:14:02",
           pr._redact("TASK-2026-12-01T09:14:02"))
        # 假令牌同样在运行时拼出来（理由见 T15）。
        fake_sk = "sk-" + "abcdefgh12345678"
        # 契约（PR#9 第二轮后）：字段级 fail-closed——含凭据的字段整条隐去。
        ck("真实 sk- 凭据仍被遮蔽",
           pr._redact("key=" + fake_sk) == pr._WHOLE_HIDE,
           pr._redact("key=" + fake_sk))
        ck("行首的 sk- 凭据也被遮蔽",
           pr._redact(fake_sk) == pr._WHOLE_HIDE,
           pr._redact(fake_sk))

    finally:
        if not keep:
            shutil.rmtree(str(tmp), ignore_errors=True)
        else:
            print("\n[keep] 临时目录保留: %s" % tmp)

        # 链接形态的项目目录一律不认：指向登记库根自身的 junction 曾能通过纯包含性判定，
        # rebuild() 会顺着它往登记库根写 project.json / profile.md（agy 第 42 轮实测）。
        _jreg = tmp / "jreg"
        (_jreg / "projects" / "aa").mkdir(parents=True, exist_ok=True)
        _old_env = os.environ.get(pr.REGISTRY_DIR_ENV)
        os.environ[pr.REGISTRY_DIR_ENV] = str(_jreg)
        _jr = _jreg / "projects" / "aa" / "junc_root"
        _mkj = subprocess.run(["cmd", "/c", "mklink", "/J", str(_jr), str(_jreg)],
                              capture_output=True, text=True)
        if _mkj.returncode == 0:
            _in = pr._inside_root(_jr)
            _dirs = [str(x) for x in pr._all_project_dirs()]
            ck("指向登记库根的 junction 不被认作项目目录",
               _in is False and not [d for d in _dirs if "junc_root" in d],
               "inside=%r dirs=%r" % (_in, _dirs))
            subprocess.run(["cmd", "/c", "rmdir", str(_jr)], capture_output=True)
        else:
            print("  [SKIP] 本机无法创建 junction，登记库 junction 判据未执行")
        if _old_env is None:
            os.environ.pop(pr.REGISTRY_DIR_ENV, None)
        else:
            os.environ[pr.REGISTRY_DIR_ENV] = _old_env

    print("\nRESULT: %s（%d 项断言）" % ("PASS" if not FAILS else "FAIL %s" % FAILS, CHECKS))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
