# -*- coding: utf-8 -*-
"""_test_doc_tree_guards.py — 「守卫的守卫」：证明 _test_registry.py 的文档树断言真的会拦人。

为什么需要这个脚本
------------------
_test_registry.py 的第 7/8/9 段（文档目录树覆盖顶层、tools/ 成员数、scripts/ 覆盖）
是防止「加了目录/技能/脚本却没写进文档」的唯一屏障。但一条**永远为真**的断言
看起来和一条有效的断言完全一样 —— 只有当有人故意破坏、而它拒绝变红时，你才知道
它已经失效。实测踩过：仓库根留了一个 .bak 文件，第 7 段因此常红，于是「破坏后确实
红了」不再证明任何事，负向测试悄悄变成了安慰剂。

本脚本在**临时副本**上做破坏 → 跑真断言 → 要求它变红 → 还原，并额外验证
「噪声文件不该触发断言」。原始文件在任何时刻都不被修改（破坏只发生在临时目录）。

用法：
    python scripts/_test_doc_tree_guards.py            # 全部用例
    python scripts/_test_doc_tree_guards.py --case 2   # 只跑第 2 个用例
退出码：0 = 全部符合预期；1 = 有用例未按预期反应（守卫已失效）。
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__:
    from . import run_checks
else:
    import run_checks

ROOT = Path(__file__).resolve().parent.parent
REGISTRY_TEST = "scripts/_test_registry.py"
WATCHED = ["SKILL.md", "README.md", "references/capability-map.md"]


def _run_registry_test(cwd: Path, env: dict[str, str]) -> tuple[int, list[str]]:
    # 明确告知被调用方「这跑在隔离副本里」：_test_registry.py 里有只对真实
    # 仓库根才成立的断言（部署同步——那是机器事实，与临时副本无关），
    # 不声明就会在噪声用例里误报，进而掩盖真正失效的守卫。
    env["AUTOSKILLS_SANDBOX"] = "1"
    proc = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", REGISTRY_TEST],
        cwd=str(cwd), capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env, timeout=120, stdin=subprocess.DEVNULL,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    fails = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("FAIL:")]
    return proc.returncode, fails


def _head_re(block: str) -> re.Pattern:
    return re.compile(r"^[│\s]*[├└]──\s+" + re.escape(block) + r"(/|\s|$)")


def _child_re() -> re.Pattern:
    return re.compile(r"^│\s+[├└]──")


def _drop_one_child(repo: Path, file: str, block: str) -> bool:
    """删掉某个块（如 scripts/）下的一个子条目。"""
    p = repo / file
    lines = p.read_text(encoding="utf-8").splitlines(True)
    start = next((i for i, l in enumerate(lines) if _head_re(block).match(l)), None)
    if start is None:
        return False
    for i in range(start + 1, len(lines)):
        if _child_re().match(lines[i]):
            del lines[i]
            p.write_text("".join(lines), encoding="utf-8", newline="\n")
            return True
        if lines[i].strip() and not _child_re().match(lines[i]):
            break
    return False


def _drop_all_children(repo: Path, file: str, block: str, keep_head: bool) -> bool:
    """删掉某个块下的全部子条目；keep_head=False 时连父行一起删。"""
    p = repo / file
    lines = p.read_text(encoding="utf-8").splitlines(True)
    start = next((i for i, l in enumerate(lines) if _head_re(block).match(l)), None)
    if start is None:
        return False
    end = start + 1
    while end < len(lines) and _child_re().match(lines[end]):
        end += 1
    head = start + 1 if keep_head else start
    p.write_text("".join(lines[:head] + lines[end:]), encoding="utf-8", newline="\n")
    return True


def _drop_last_matrix_row(repo: Path) -> bool:
    p = repo / "references" / "capability-map.md"
    lines = p.read_text(encoding="utf-8").splitlines(True)
    for i in range(len(lines) - 1, -1, -1):
        if re.match(r"^\|\s*\d{2}\s*\|", lines[i]):
            del lines[i]
            p.write_text("".join(lines), encoding="utf-8", newline="\n")
            return True
    return False


def _add_noise(repo: Path) -> list[Path]:
    made = []
    bak = repo / "SKILL.md.bak-guardcheck"
    swp = repo / ".guard-check.swp"
    bak.write_bytes((repo / "SKILL.md").read_bytes())
    swp.write_text("x", encoding="utf-8")
    made += [bak, swp]
    return made


def _tamper_ledger_description(repo: Path) -> bool:
    """把 registry.json 里某条 description 改花，模拟「台账与 SKILL.md 脱节」。"""
    import json as _json
    f = repo / "tools" / "registry.json"
    try:
        data = _json.loads(f.read_text(encoding="utf-8"))
        key = sorted(data["tools"])[0]
        # 只在原文后追加一句，保留「触发条件」形态 —— 否则会先被第 3c 段
        # （description 必须有触发条件）抓到，验证不到第 11 段（台账脱节）。
        data["tools"][key]["description"] = (
            str(data["tools"][key].get("description") or "").rstrip() + " Use when tampered.")
        f.write_text(_json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                     encoding="utf-8", newline="\n")
        return True
    except Exception:
        return False


def _break_count_anchor(repo: Path) -> bool:
    """改掉 sync_skill_counts 的一条锚点前缀，模拟「文档措辞变了、RULES 没跟着改」。"""
    import ast
    try:
        module = ast.parse((repo / "scripts" / "sync_skill_counts.py").read_text(encoding="utf-8"))
        rules = next(ast.literal_eval(n.value) for n in module.body if isinstance(n, ast.Assign)
                     and any(getattr(t, "id", None) == "RULES" for t in n.targets))
        rel, prefix, suffix = rules[0][:3]
        f = repo / rel
        before = f.read_text(encoding="utf-8")
        after, count = re.subn(re.escape(prefix) + "(?=[0-9]+" + re.escape(suffix) + ")", "BROKEN ", before)
        if count != 1:
            return False
        f.write_text(after, encoding="utf-8", newline="\n")
        return True
    except (OSError, SyntaxError, ValueError, StopIteration, IndexError):
        return False


def _drop_count_rule(repo: Path) -> bool:
    """移除一条本可正确匹配的规则，其余规则应仍然全部匹配。"""
    import ast
    file = repo / "scripts" / "sync_skill_counts.py"
    source = file.read_text(encoding="utf-8")
    assign = next((node for node in ast.parse(source).body if isinstance(node, ast.Assign)
                   and any(getattr(t, "id", "") == "RULES" for t in node.targets)), None)
    if not assign:
        return False
    rules = ast.literal_eval(assign.value)
    if not rules:
        return False
    lines = source.splitlines(keepends=True)
    lines[assign.lineno - 1:assign.end_lineno] = [f"RULES = {rules[1:]!r}\n"]
    file.write_text("".join(lines), encoding="utf-8", newline="\n")
    return True


CASES = [
    ("删 SKILL.md 树里 scripts/ 的一个子条目",
     lambda r: _drop_one_child(r, "SKILL.md", "scripts")),
    ("删 README.md 里 tools/ 的全部子条目",
     lambda r: _drop_all_children(r, "README.md", "tools", keep_head=True)),
    ("删 SKILL.md 里 scripts/ 的全部子条目",
     lambda r: _drop_all_children(r, "SKILL.md", "scripts", keep_head=True)),
    ("删 SKILL.md 里 scripts/ 整块（含父行）",
     lambda r: _drop_all_children(r, "SKILL.md", "scripts", keep_head=False)),
    ("删 capability-map.md 最后一行矩阵",
     _drop_last_matrix_row),
    ("篡改 registry.json 的一条 description（模拟忘记重扫台账）",
     _tamper_ledger_description),
    ("改掉计数同步器的一条锚点（模拟文档措辞变了、RULES 没跟着改）",
     _break_count_anchor),
    ("删掉一条有效计数规则，保留原文档", _drop_count_rule),
]


# 只接受指定断言的失败。其它检查意外变红不能替代本用例。
EXPECTED = (
    "SKILL.md 脚本树覆盖全部 .py",
    "README.md 工具树成员数等于台账",
    "SKILL.md 脚本树覆盖全部 .py",
    "SKILL.md 目录树覆盖全部顶层",
    "矩阵行数等于成员数",
    "台账 description 与 SKILL.md 一致",
    "计数同步器的锚点全部命中",
    "计数同步器覆盖三份文档的成员数与分发数",
)


def main() -> int:
    ap = argparse.ArgumentParser(description="验证文档树守卫是否真的会拦截脱节")
    ap.add_argument("--case", type=int, choices=range(1, len(CASES) + 1),
                    help="只跑指定用例序号（从 1 起）")
    args = ap.parse_args()
    if importlib.util.find_spec("yaml") is None:
        print("[SKIP] 缺少 PyYAML，无法运行文档与登记表校验")
        return 3

    print("=" * 72)
    print("  守卫的守卫：文档树断言有效性验证（破坏 → 必须变红 → 还原）")
    print("=" * 72)

    failures = []
    selected = [(i + 1, n, f) for i, (n, f) in enumerate(CASES)
                if args.case is None or args.case == i + 1]

    source = run_checks.snapshot(ROOT)
    for idx, name, mutate in selected:
        with tempfile.TemporaryDirectory(prefix="doctree-guard-") as tmp:
            repo, env = run_checks._fixtures(Path(tmp), source, "doc_tree_guards")
            if not mutate(repo):
                print(f"[SKIP] #{idx} {name} —— 锚点未命中（文档结构可能已变）")
                failures.append(f"#{idx} {name}: 锚点未命中")
                continue
            rc, fails = _run_registry_test(repo, env)
            if rc == 0:
                print(f"[FAIL] #{idx} {name} —— 破坏了却没变红，守卫已失效")
                failures.append(f"#{idx} {name}: 未拦截")
            elif not fails:
                # rc != 0 但一条 FAIL 行都没有 = 被测脚本自己崩了（典型原因：缺
                # PyYAML 时 import 就抛异常），判据根本没执行。只看 rc 会把它
                # 印成 [ OK ]，于是「守卫有效」变成安慰剂 —— 实测踩过这一处。
                print(f"[FAIL] #{idx} {name} —— rc={rc} 但没有任何 FAIL 行："
                      f"被测脚本崩了，判据未执行，不能算守卫有效")
                failures.append(f"#{idx} {name}: 被测脚本崩溃（无 FAIL 行）")
            elif not any(EXPECTED[idx - 1] in line for line in fails):
                print(f"[FAIL] #{idx} {name}  指定断言未拦截，实际报错 {fails[0][:120]}")
                failures.append(f"#{idx} {name}  未触发指定断言")
            else:
                first = next(s for s in fails if EXPECTED[idx - 1] in s)
                print(f"[ OK ] #{idx} {name}")
                # 演示行必须与"真失败"在输出上可区分：直接重打 "FAIL:" 会让
                # "rc=0 但输出含 FAIL:" 成为无法机器判定的状态，而"只看 rc"正是
                # 被绕过的判据（grok 评审 B2）。改用独立前缀后，门禁可以要求
                # "rc==0 时输出不得含任何裸 FAIL:"，同时保留演示证据。
                print(f"         EXPECT-FAIL: {first[len('FAIL:'):].strip()[:100]}")

    # 噪声用例：加了 .bak / .swp 不应触发断言
    with tempfile.TemporaryDirectory(prefix="doctree-clean-") as tmp:
        repo, env = run_checks._fixtures(Path(tmp), source, "doc_tree_guards")
        _add_noise(repo)
        rc, fails = _run_registry_test(repo, env)
        if rc == 0 and not fails:
            print("[ OK ] 噪声文件（*.bak / *.swp）不触发断言")
        else:
            print("[FAIL] 噪声文件触发了断言，负向测试会被它掩盖")
            for f in fails[:2]:
                print(f"         {f[:110]}")
            failures.append("噪声用例: 误报")

    print("=" * 72)
    if failures:
        print(f"  验收：{len(selected) + 1 - len(failures)}/{len(selected) + 1} 通过 —— 有守卫失效")
        for f in failures:
            print(f"    - {f}")
        print("=" * 72)
        return 1
    print(f"  验收：{len(selected) + 1}/{len(selected) + 1} 通过 —— 全部守卫有效")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    sys.exit(main())