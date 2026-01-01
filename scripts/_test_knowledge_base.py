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


def main():
    if not SCRIPT.is_file():
        print("[SKIP] 找不到 %s" % SCRIPT)
        return 0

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
