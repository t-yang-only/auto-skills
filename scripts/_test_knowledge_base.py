#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""_test_knowledge_base.py — 本地知识库注册表与检索的守卫

守的是「定义得进、查得出来、坏路径不许进」这三件事，而不是实现细节：
  1. add/list/use/remove 的往返与默认库切换（含「删掉默认库后谁来当默认」）；
  2. 路径不存在 / 库名重名 / 非法库名 —— 必须非零退出并说清原因，
     不能静默接受（静默接受的后果是「检索永远 0 条」被误读成「库里没有」）；
  3. 检索：命中要给 文件:行号；`.git` 之类目录里的 md 不得被扫到；
     未命中要 rc=0（「没有」不是「出错」）；
  4. 迁移：老安装只有 obsidian_bridge 的 vault_path 时，首次 load 自动收编为 main。

隔离方式：注册表与 bridge 配置都用环境变量指到临时目录，不碰真仓库。
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

SCRIPT = pathlib.Path(__file__).resolve().parent / "knowledge_base.py"
FAILS = []
TOTAL = [0]


def check(name, cond, detail=""):
    TOTAL[0] += 1
    if cond:
        print("  [PASS] %s" % name)
    else:
        print("  [FAIL] %s%s" % (name, ("  -- " + str(detail)) if detail else ""))
        FAILS.append(name)


def run(args, env):
    e = dict(os.environ)
    e.update(env)
    p = subprocess.run([sys.executable, str(SCRIPT)] + args,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, encoding="utf-8", errors="replace",
                       cwd=str(SCRIPT.parent), env=e)
    return p.returncode, (p.stdout or "").strip()


def write(p, text):
    pathlib.Path(p).parent.mkdir(parents=True, exist_ok=True)
    pathlib.Path(p).write_text(text, encoding="utf-8")


def _skip_exit(reason):
    """前置条件缺失 → 判据未执行，三态退出。

    旧写法是 print 一行 [SKIP] + RESULT: SKIP + return 0：门禁把 rc=0
    读成「通过」，而实际上一条判据都没跑。现在默认 rc=3（NOT PASS），
    只有显式加 --allow-skip 才按放行处理。
    """
    print("\nRESULT: NOT PASS（判据未执行）")
    if "--allow-skip" in sys.argv:
        print("  [WARN] --allow-skip：按放行处理（%s）" % reason)
        return 0
    print("  NOT PASS: %s —— 判据未执行，不计入通过"
          "（确认本机确实无法满足可加 --allow-skip 放行）" % reason)
    return 3


def main():
    if not SCRIPT.is_file():
        print("[SKIP] 找不到 %s" % SCRIPT)
        return _skip_exit("找不到 %s" % SCRIPT)

    tmp = tempfile.mkdtemp(prefix="as-kb-")
    try:
        reg = os.path.join(tmp, "registry.json")
        nobridge = os.path.join(tmp, "no-bridge.json")
        lib1 = os.path.join(tmp, "lib1")
        lib2 = os.path.join(tmp, "lib2")
        env = {"KNOWLEDGE_BASE_REGISTRY": reg, "KNOWLEDGE_BASE_BRIDGE_CFG": nobridge}

        write(os.path.join(lib1, "notes", "alpha.md"),
              "# Alpha\n\n这里有独特关键词ALPHA。\n")
        write(os.path.join(lib1, ".git", "secret.md"),
              "独特关键词ALPHA 不该被检索扫到\n")
        write(os.path.join(lib2, "beta.md"),
              "# Beta\n\n另一处关键词BETA。\n")

        print("\n[1] add / list 往返")
        rc, out = run(["list"], env)
        check("空注册表 list 正常退出并提示如何添加",
              rc == 0 and "未定义" in out, "rc=%d out=%r" % (rc, out[:120]))

        rc, out = run(["add", "lib1", lib1], env)
        check("add 已有目录成功", rc == 0 and "已添加" in out, "rc=%d out=%r" % (rc, out[:200]))
        check("add 后注册表落盘", os.path.isfile(reg), reg)

        rc, out = run(["list"], env)
        check("list 能看到刚加的库且标为默认", rc == 0 and "lib1" in out and "*" in out,
              "rc=%d out=%r" % (rc, out[:200]))

        rc, out = run(["add", "lib2", lib2], env)
        check("add 第二个库成功", rc == 0 and "已添加" in out, "rc=%d out=%r" % (rc, out[:200]))

        print("\n[2] 坏输入必须被拒绝（非零退出 + 说清原因）")
        rc, out = run(["add", "lib3", os.path.join(tmp, "does-not-exist")], env)
        check("路径不存在 → 非零退出", rc != 0 and "路径不存在" in out,
              "rc=%d out=%r" % (rc, out[:160]))

        rc, out = run(["add", "lib1", lib2], env)
        check("库名重名 → 非零退出", rc != 0 and "已存在" in out,
              "rc=%d out=%r" % (rc, out[:160]))

        rc, out = run(["add", "bad name", lib2], env)
        check("库名含空白 → 非零退出", rc != 0 and "库名" in out,
              "rc=%d out=%r" % (rc, out[:160]))

        rc, out = run(["add", "libx", lib2, "--type", "nonsense"], env)
        check("非法 --type → 非零退出", rc != 0,
              "rc=%d out=%r" % (rc, out[:160]))

        print("\n[3] 检索")
        rc, out = run(["search", "ALPHA"], env)
        check("命中给出 文件:行号", rc == 0 and "notes/alpha.md:3" in out,
              "rc=%d out=%r" % (rc, out[:300]))
        check("跳过 .git 目录内的 md", ".git" not in out and "secret.md" not in out,
              "out=%r" % out[:300])

        rc, out = run(["search", "ALPHA", "--kb", "lib2"], env)
        check("指定库检索不到时 rc=0 且说明未命中",
              rc == 0 and "未命中" in out, "rc=%d out=%r" % (rc, out[:200]))

        rc, out = run(["search", "BETA", "--kb", "lib2"], env)
        check("在另一个库能检索到", rc == 0 and "beta.md" in out,
              "rc=%d out=%r" % (rc, out[:200]))

        rc, out = run(["search", "ALPHA", "--limit", "1"], env)
        check("--limit 生效", rc == 0 and "上限 1" in out, "rc=%d out=%r" % (rc, out[:200]))

        print("\n[4] 默认库切换与移除")
        rc, out = run(["use", "lib2"], env)
        check("use 切换默认库", rc == 0, "rc=%d out=%r" % (rc, out[:160]))
        rc, out = run(["status"], env)
        check("status 反映新默认库", "lib2" in out and rc == 0,
              "rc=%d out=%r" % (rc, out[:300]))

        rc, out = run(["remove", "lib2"], env)
        check("移除默认库后默认切到剩下的库", rc == 0 and "lib1" in out,
              "rc=%d out=%r" % (rc, out[:200]))
        with open(reg, encoding="utf-8") as f:
            data = json.load(f)
        check("注册表里确实只剩一个库且默认已改",
              len(data.get("bases") or []) == 1 and data.get("default") == "lib1",
              json.dumps(data, ensure_ascii=False)[:300])

        rc, out = run(["remove", "nope"], env)
        check("移除不存在的库 → 非零退出", rc != 0,
              "rc=%d out=%r" % (rc, out[:160]))

        rc, out = run(["files", "--kb", "lib1"], env)
        check("files 列出库内 md", rc == 0 and "alpha.md" in out,
              "rc=%d out=%r" % (rc, out[:200]))

        print("\n[5] 老安装迁移：从 obsidian_bridge 的 vault_path 收编")
        tmp2 = tempfile.mkdtemp(prefix="as-kb-mig-")
        try:
            reg2 = os.path.join(tmp2, "registry.json")
            bridge = os.path.join(tmp2, "bridge.json")
            write(bridge, json.dumps({"vault_path": lib1}, ensure_ascii=False))
            env2 = {"KNOWLEDGE_BASE_REGISTRY": reg2, "KNOWLEDGE_BASE_BRIDGE_CFG": bridge}
            rc, out = run(["list"], env2)
            check("首次 load 自动注册 main 并设为默认",
                  rc == 0 and "main" in out, "rc=%d out=%r" % (rc, out[:300]))
            with open(reg2, encoding="utf-8") as f:
                d2 = json.load(f)
            check("迁移结果落盘且带来源说明",
                  d2.get("default") == "main"
                  and "obsidian_bridge" in json.dumps(d2, ensure_ascii=False),
                  json.dumps(d2, ensure_ascii=False)[:300])
        finally:
            shutil.rmtree(tmp2, ignore_errors=True)

        print("\n[6] 注册表保全与检索边界")
        current = pathlib.Path(reg)
        before = current.read_bytes()
        try:
            for idx, body in enumerate((
                    b'{', b'{"bases":[],"bases":[]}', b'{"version":true,"bases":[]}',
                    b'{"bases":[],"extra":1e999}', b'{"bases":[],"extra":NaN}',
                    b'{"bases":[{"name":"item","path":"."}]}',
                    b'{"bases":[{"name":"item","path":false}]}', b'{"bases":{},"default":null}',
                    b'{"bases":[{"name":"item","path":"a","readonly":"false"}]}')):
                current.write_bytes(body)
                rc, out = run(["add", "new", lib2], env)
                check("损坏的目录清单不被覆盖 #%d" % idx,
                      rc != 0 and current.read_bytes() == body and "Traceback" not in out,
                      "rc=%d" % rc)
        finally:
            current.write_bytes(before)
        rc, out = run(["add", "alpha\nbeta", lib2], env)
        check("库名含换行不写入", rc != 0 and current.read_bytes() == before)
        current.write_bytes(before)
        rc, out = run(["add", "noisy", lib2, "--desc", "one\ntwo"], env)
        check("描述含换行不写入", rc != 0 and current.read_bytes() == before)
        current.write_bytes(before)
        ambiguous = {"version": 1, "default": "missing-library", "bases": [
            {"name": "first", "path": lib1}, {"name": "second", "path": lib2}]}
        try:
            for default in ("missing-library", ""):
                ambiguous["default"] = default
                saved = json.dumps(ambiguous).encode("utf-8")
                current.write_bytes(saved)
                for args in (["files"], ["search", "ALPHA"]):
                    rc, out = run(args, env)
                    check("默认库失效或未选中时不读取其它库 " + args[0],
                          rc != 0 and "--kb" in out and "alpha.md" not in out
                          and current.read_bytes() == saved, out[:120])
                rc, out = run(["status"], env)
                check("默认库异常显示修复方法", rc != 0 and "use" in out, out[:130])
                rc, out = run(["search", "ALPHA", "--kb", "first"], env)
                check("显式选择可用库不会改动失效的默认库",
                      rc == 0 and "alpha.md:3" in out and current.read_bytes() == saved, out[:90])
                rc, out = run(["use", "second"], env)
                check("可修复默认库", rc == 0 and json.loads(current.read_bytes())["default"] == "second")
        finally:
            current.write_bytes(before)
        write(os.path.join(lib1, "agent_word", "timeline.md"), "fixture scratch material\n")
        rc, out = run(["search", "scratch material"], env)
        check("项目协作台账不参与知识检索", rc == 0 and "timeline.md" not in out, out[:120])
        write(os.path.join(lib1, "notes", "long.md"),
              "前置" * 500 + " 末尾提示 " + "内容" * 20 + "\nCafe\u0301 规范化\n")
        rc, out = run(["search", "末尾提示"], env)
        snippet = next((l for l in out.splitlines() if "long.md:1:" in l), "")
        check("长行片段包含真实命中的位置", rc == 0 and "末尾提示" in snippet and len(snippet) < 238)
        rc, out = run(["search", "CAFÉ"], env)
        check("UTF-8 组合字符和预组字符都能检索", rc == 0 and "long.md:2:" in out, out[:120])
        from unittest.mock import patch
        import knowledge_base as api
        def denied(_root, *, onerror=None, **options):
            if onerror:
                onerror(PermissionError("unreadable fixture"))
            return iter(())
        with patch.object(api.os, "walk", side_effect=denied):
            try:
                api.search({"path": lib1}, "phrase")
            except api.RegistryError as exc:
                check("目录权限不足时不报告空结果或回显路径", "unreadable fixture" not in str(exc))
            else:
                check("目录权限不足时不报告空结果或回显路径", False)
        write(os.path.join(lib1, "strasse.md"), "# Straße\nA line for comparison\n")
        write(os.path.join(lib1, "Secrets", "foreign.md"), "This must remain hidden\n")
        write(os.path.join(lib1, ".hidden.md"), "This must remain hidden\n")
        original = pathlib.Path(tmp, "outside.md")
        original.write_text("This must remain hidden\n", encoding="utf-8")
        os.link(original, pathlib.Path(lib1, "outside.md"))
        rc, out = run(["search", "STRASSE"], env)
        check("Unicode 大小写折叠", rc == 0 and "strasse.md:1" in out, out[:160])
        rc, out = run(["search", "remain hidden"], env)
        check("隐藏文件、凭据目录和跨目录硬链接不被检索", rc == 0 and "未命中" in out, out[:160])
        rc, out = run(["files"], env)
        check("检索和文件列表使用相同的过滤规则",
              rc == 0 and not any(x in out for x in ("outside.md", "foreign.md", ".hidden.md")), out[:160])

        print("\n[7] 旧库迁移与同时添加")
        catalog = pathlib.Path(tmp, "adopt.json")
        bridge = pathlib.Path(tmp, "bridge.json")
        write(bridge, json.dumps({"vault_path": lib1}))
        alt = dict(os.environ, KNOWLEDGE_BASE_REGISTRY=str(catalog), KNOWLEDGE_BASE_BRIDGE_CFG=str(bridge))
        commands = [["list"], ["add", "two", lib2], ["add", "three", lib1]]
        procs = [subprocess.Popen([sys.executable, "-B", str(SCRIPT), *args], env=alt,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                 for args in commands]
        for proc in procs:
            proc.communicate(timeout=45)
        final = json.loads(catalog.read_text(encoding="utf-8"))
        check("迁移与两个并发写入均保留", all(p.returncode == 0 for p in procs)
              and {b["name"] for b in final["bases"]} == {"main", "two", "three"}
              and final["default"] == "main")
        catalog.unlink()
        write(bridge, "[]")
        rc, out = run(["list"], alt)
        check("结构错误的旧配置保留原件且不产生空注册表",
              rc != 0 and not catalog.exists() and "Traceback" not in out
              and bridge.read_text(encoding="utf-8") == "[]", out[:130])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n%s  %d 项，失败 %d 项" % (
        "OK" if not FAILS else "FAILED", TOTAL[0], len(FAILS)))
    if FAILS:
        for f in FAILS:
            print("  - %s" % f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
