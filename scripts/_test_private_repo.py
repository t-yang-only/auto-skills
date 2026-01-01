# -*- coding: utf-8 -*-
"""私有库（private_repo.py）判据：项目说明 / 时间线 / 首次提醒 / 同意才建 / 建库全链路。

隔离口径：`AUTO_SKILLS_MEMORY_DIR` 指向临时目录，任何写操作都不得落到真实 `.evolution/`。
本文件覆盖 2026-12-06 独立复核（agy 第 66 轮）指出的全部假绿与盲区：
状态文件落点、成员为空、日期断言被页脚污染、真实目录只比文件名、CLI 没查退出码、
以及 `init` 全链路（先提交后建远端 / 推送失败如实回报 / 幂等）。
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

# git 提交在测试里必须与机器配置无关（否则「没配 user.email」会被当成逻辑失败）
for _k, _v in (("GIT_AUTHOR_NAME", "pr-test"), ("GIT_AUTHOR_EMAIL", "pr@test.invalid"),
               ("GIT_COMMITTER_NAME", "pr-test"), ("GIT_COMMITTER_EMAIL", "pr@test.invalid")):
    os.environ.setdefault(_k, _v)

TMP = Path(tempfile.mkdtemp(prefix="pr_test_"))
MEM = TMP / "memory"
(MEM / "daily").mkdir(parents=True)
(TMP / "stats").mkdir(parents=True)
(TMP / "journal").mkdir(parents=True)
# 提醒状态文件显式指到私有库之外：既是「不落进私有库」这条契约的落点，也让隔离环境下的
# 提醒路径可测（隔离变量本身会抑制提醒，显式指定状态文件表示「这次是专门测它」）。
NOTICE_DIR = Path(tempfile.mkdtemp(prefix="pr_notice_"))
os.environ["AUTO_SKILLS_NOTICE_STATE"] = str(NOTICE_DIR / "private-repo-notice-testhost")

# 故意用「离今天很远」的固定日期：页脚自带今天日期，用今天当断言会让判据恒真。
D1, D2, D3 = "2026-01-01", "2026-01-02", "2026-01-03"
(MEM / "daily" / ("%s.md" % D1)).write_text(
    "# 日志\n\n[id:1a2b3c4d] [%s] 修了路由的安全让位判据\n§\n" % D1, encoding="utf-8")
_eight = ["# 日志", ""]
for i in range(1, 15):
    _eight.append("[id:%08x] [%s] 第 %d 条工作记录：具体做了什么 %d" % (i * 7, D2, i, i))
    _eight.append("§")
(MEM / "daily" / ("%s.md" % D2)).write_text("\n".join(_eight) + "\n", encoding="utf-8")
(MEM / "daily" / "README.md").write_text("# 不是日期\n", encoding="utf-8")

# 只有流水与账本、没有 daily 的那一天：必须仍然出现在时间线里
(TMP / "stats" / "skill-usage-test.jsonl").write_text(
    "\n".join(json.dumps(r, ensure_ascii=False) for r in (
        {"ts": D3 + "T10:00:00", "skills": ["code-review"], "n_skills": 1},
        {"ts": D3 + "T11:00:00", "skills": ["code-review", "security-best-practices"], "n_skills": 2},
        {"ts": D1 + "T09:00:00", "skills": ["debugging"], "n_skills": 1},
    )) + "\n", encoding="utf-8")
(TMP / "journal" / "ops-test.jsonl").write_text(
    "\n".join(json.dumps({"ts": D3 + "T12:00:00", "event": "x"},
                         ensure_ascii=False) for _ in range(2)) + "\n", encoding="utf-8")
# 另一台机器的流水也必须被算进来（私有库是多端的）
(TMP / "journal" / "ops-otherhost.jsonl").write_text(
    json.dumps({"ts": D3 + "T13:00:00", "event": "y"}, ensure_ascii=False) + "\n", encoding="utf-8")

os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(MEM)
# 本套件 import 了 wizard_setup 并在子进程里跑 auto_router —— 按账本隔离契约必须带隔离记号，
# 否则任何「顺手路由一下」都会往真实 .evolution/stats 记一行假调用。
os.environ["AUTO_SKILLS_STATS_DIR"] = str(TMP / "stats_iso")
SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

RESULTS = []


def check(name, ok, detail=None):
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name + ("" if ok else "  <- %r" % (detail,)))


REAL_EVO = SCRIPTS.parent / ".evolution"
REAL_MEM = REAL_EVO / "memory"
# 两份入口 2026-12-05 已搬到 .evolution 根目录。这里必须跟着改：比对不存在的路径
# 会让「真实文件被测试改写」这条检查恒绿（None == None）——agy 第 68 轮指出。
REAL_DOCS = {"PROJECT.md": REAL_EVO / "PROJECT.md", "TIMELINE.md": REAL_EVO / "TIMELINE.md"}
REAL_DIAG = REAL_EVO / ".private-repo-notice"


def _digest(p):
    import hashlib
    try:
        return hashlib.sha256(Path(p).read_bytes()).hexdigest()
    except OSError:
        return None


_real_before = {n: _digest(p) for n, p in REAL_DOCS.items()}
_real_names_before = sorted(p.name for p in REAL_MEM.glob("*")) if REAL_MEM.exists() else []
_real_diag_before = REAL_DIAG.exists()

import agent_memory as am          # noqa: E402
import private_repo as pr         # noqa: E402

_saved_ns = os.environ.pop("AUTO_SKILLS_NOTICE_STATE", None)
try:
    REAL_NOTICE = pr.notice_state_path()      # 默认落点（%LOCALAPPDATA%/auto-skills/...）
finally:
    if _saved_ns is not None:
        os.environ["AUTO_SKILLS_NOTICE_STATE"] = _saved_ns
_real_notice_before = (_digest(REAL_NOTICE),
                       REAL_NOTICE.stat().st_mtime_ns if REAL_NOTICE.exists() else None)

# 1) 隔离生效
check("隔离：memory_dir() 跟着 AUTO_SKILLS_MEMORY_DIR",
      str(am.memory_dir()) == str(MEM), str(am.memory_dir()))
check("隔离：private_root() 是记忆层上一层",
      str(pr.private_root()) == str(TMP), str(pr.private_root()))

# 2) status
st = pr.status()
check("status：未配置（configured=False）", st["configured"] is False, st)
check("status：不是 git 仓库（is_git=False）", st["is_git"] is False, st)
check("status：报告不安全根（本次应为 None）", st["unsafe_root"] is None, st.get("unsafe_root"))

# 3) 提醒：限频 + 只走 stderr + 不落进私有库
buf_err, buf_out = io.StringIO(), io.StringIO()
_files_before_notice = sorted(p.name for p in TMP.glob("*"))
with redirect_stderr(buf_err), redirect_stdout(buf_out):
    shown1 = pr.notice_if_unconfigured()
    shown2 = pr.notice_if_unconfigured()
check("提醒：第一次返回 True", shown1 is True, shown1)
check("提醒：同一天第二次不再提醒（限频）", shown2 is False, shown2)
check("提醒：文案提到「私有库 / 同意 / 照常」",
      all(k in buf_err.getvalue() for k in ("私有库", "同意", "照常")), buf_err.getvalue()[:200])
check("提醒：stdout 保持空（不污染 JSON 通道）", buf_out.getvalue() == "", buf_out.getvalue())
check("提醒：状态文件不在私有库内（否则会被提交并同步到他机）",
      pr.private_root() not in pr.notice_state_path().parents,
      str(pr.notice_state_path()))
check("提醒：状态文件落在本机用户目录且带主机名",
      pr.notice_state_path().name.startswith("private-repo-notice-"), pr.notice_state_path().name)
# 上面两条用的是显式指定的路径。**默认路径**必须单独验一次：否则「默认落点被改回私有库内」
# 这种回退不会被任何判据抓到（实测变异 M67-3 就是这么漏的）。
_saved_state_env = os.environ.pop("AUTO_SKILLS_NOTICE_STATE", None)
try:
    _default_state = pr.notice_state_path()
finally:
    if _saved_state_env is not None:
        os.environ["AUTO_SKILLS_NOTICE_STATE"] = _saved_state_env
check("提醒：默认状态文件也不在私有库内（去掉显式路径时）",
      pr.private_root() not in _default_state.parents
      and _default_state.name.startswith("private-repo-notice-"), _default_state)
check("提醒：写状态文件不改变私有库内容",
      sorted(p.name for p in TMP.glob("*")) == _files_before_notice,
      set(sorted(p.name for p in TMP.glob("*"))) ^ set(_files_before_notice))

# 4) init：未同意 → 不做任何事；dry-run → 一个字节都不写
_snap = sorted(str(p.relative_to(TMP)) for p in TMP.rglob("*") if ".git" not in p.parts)
res0 = pr.init(consent=False)
check("init：未同意不建立", res0.get("created") is False and res0.get("reason") == "no-consent", res0)
check("init：未同意不产生 .git", not (TMP / ".git").exists())
res1 = pr.init(consent=True, dry_run=True)
check("init dry-run：给出计划且不建立",
      res1.get("reason") == "dry-run" and len(res1.get("plan") or []) >= 5, res1)
check("init dry-run：仍未产生 .git", not (TMP / ".git").exists())
check("init dry-run：磁盘上没有任何新文件/新目录（承诺「不碰磁盘」）",
      sorted(str(p.relative_to(TMP)) for p in TMP.rglob("*") if ".git" not in p.parts) == _snap,
      set(sorted(str(p.relative_to(TMP)) for p in TMP.rglob("*"))) ^ set(_snap))

# 5) 推送结果如实回报（无远端=失败；本地裸远端=成功）
def _git(repo, *args):
    return subprocess.run(["git"] + list(args), cwd=str(repo), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


_work = TMP / "pushwork"
_work.mkdir()
_git(_work, "init")
_git(_work, "commit", "--allow-empty", "-m", "init")
_res_no = pr._push_and_report(_work)
check("推送回报：没有远端时 pushed=False 且带错误",
      _res_no.get("pushed") is False and bool(_res_no.get("error")), _res_no)

_bare = TMP / "bare.git"
_bare.mkdir()
_git(_bare, "init", "--bare")
_git(_work, "remote", "add", "origin", str(_bare))
_check_ok = pr._push_and_report(_work)
check("推送回报：有本地远端时 pushed=True 且无错误",
      _check_ok.get("pushed") is True and _check_ok.get("error") is None, _check_ok)

# 5.5) 提交范围：add / diff / commit 必须共用同一范围（sync 关闭时排除 memory/）。
# codex 第 127 轮复核 + 临时仓库复现：范围只加在 `git add` 上是假守卫——
# `git commit` 提交的是索引，索引里早先被别的路径暂存的 memory/ 改动照样进提交。
_scope = TMP / "scope_work"
_scope.mkdir()
_git(_scope, "init")
_git(_scope, "config", "user.email", "a@b.c")
_git(_scope, "config", "user.name", "t")
(_scope / "PROJECT.md").write_text("v1\n", encoding="utf-8")
_git(_scope, "add", "-A")
_git(_scope, "commit", "-m", "init")
(_scope / "memory").mkdir()
(_scope / "memory" / "LEAK.txt").write_text("secret\n", encoding="utf-8")
_git(_scope, "add", "memory/LEAK.txt")        # 模拟别的路径留下的暂存
(_scope / "TIMELINE.md").write_text("day1\n", encoding="utf-8")

_saved_sync = pr._sync_enabled
try:
    pr._sync_enabled = lambda: False
    _r_off = pr.stage_and_commit(_scope, "chore: init")
    _names_off = _git(_scope, "show", "--name-only", "--format=", "HEAD").stdout
    check("提交范围：sync 关闭时 memory/ 的既有暂存改动不得进提交",
          _r_off.get("ok") is True and "memory/" not in _names_off, (_r_off, _names_off))
    check("提交范围：本次该交的 TIMELINE.md 必须真的进了提交",
          "TIMELINE.md" in _names_off, _names_off)
    check("提交范围：memory/ 的工作树内容仍在（既没删也没提交）",
          (_scope / "memory" / "LEAK.txt").exists(), None)

    # 幂等：只有 memory/ 有改动时，diff 判断若不跟着收窄就会判「有改动」→
    # 空提交 → 非零 → 幂等重跑被误报成 git-commit-failed。
    _head0 = _git(_scope, "rev-parse", "HEAD").stdout.strip()
    (_scope / "memory" / "LEAK2.txt").write_text("more\n", encoding="utf-8")
    _git(_scope, "add", "memory/LEAK2.txt")
    _r_idem = pr.stage_and_commit(_scope, "chore: again")
    _head1 = _git(_scope, "rev-parse", "HEAD").stdout.strip()
    check("提交范围：只有 memory/ 有改动时不产生空提交、HEAD 不变",
          _r_idem.get("ok") is True and _r_idem.get("committed") is False
          and _head0 == _head1, (_r_idem, _head0 == _head1))

    # 对照：sync 打开时 memory/ 必须照常进提交（不能排除成「永远不同步」）
    _on = TMP / "scope_on"
    _on.mkdir()
    _git(_on, "init")
    _git(_on, "config", "user.email", "a@b.c")
    _git(_on, "config", "user.name", "t")
    (_on / "memory").mkdir()
    (_on / "memory" / "KEEP.txt").write_text("keep\n", encoding="utf-8")
    (_on / "PROJECT.md").write_text("v1\n", encoding="utf-8")
    pr._sync_enabled = lambda: True
    _r_on = pr.stage_and_commit(_on, "chore: init")
    _names_on = _git(_on, "show", "--name-only", "--format=", "HEAD").stdout
    check("提交范围：sync 打开时 memory/ 必须照常进提交（不是永远排除）",
          _r_on.get("ok") is True and "memory/KEEP.txt" in _names_on, (_r_on, _names_on))
finally:
    pr._sync_enabled = _saved_sync

# 6) 生成物：PROJECT.md 必须是「真的有人类可读信息」，不是硬编码常量
p_proj = pr.build_project()
check("PROJECT.md：生成成功（落点未被改道）", p_proj is not None, p_proj)
text = p_proj.read_text(encoding="utf-8") if p_proj else ""
check("PROJECT.md：写明项目名与一句话作用",
      "auto-skills" in text and "## 一句话" in text and len(text) > 800, len(text))
check("PROJECT.md：一句话是中文（不是只剩英文标语）",
      bool(pr._CJK_RE.search(text.split("## 一句话")[1].split("##")[0])),
      text.split("## 一句话")[1][:120] if "## 一句话" in text else "")
check("PROJECT.md：能力清单带真实成员数（>0）",
      "## 能力清单" in text and "0 个可选成员" not in text, text[text.find("## 能力清单"):][:80])
check("PROJECT.md：含目录入口", "## 目录入口" in text, None)
check("PROJECT.md：指向 TIMELINE.md（怎么查某天做了什么）", "TIMELINE.md" in text, None)
_saved_members = pr._members_by_category
_text_before = text
pr._members_by_category = lambda: {}
check("PROJECT.md：成员表为空时**拒绝生成**（不写 0 个成员的假清单）",
      pr.build_project() is None, None)
pr._members_by_category = _saved_members
check("PROJECT.md：拒绝生成时原文件不被覆盖",
      (p_proj.read_text(encoding="utf-8") if p_proj else "") == _text_before, None)

# 7) TIMELINE.md：日期并集 / 条目完整 / 倒序 / 统计口径
p_tl = pr.build_timeline()
tl = p_tl.read_text(encoding="utf-8") if p_tl else ""
check("TIMELINE.md：生成成功", p_tl is not None, p_tl)
check("TIMELINE.md：标注自动生成", "自动生成" in tl and "不要手改" in tl, None)
check("TIMELINE.md：只有流水/账本的那一天也出现（日期取三条来源的并集）", D3 in tl, D3)
check("TIMELINE.md：非日期文件（README.md）不被当成日期",
      "| README" not in tl and "README.md |" not in tl, None)
check("TIMELINE.md：倒序（01-03 在 01-02 之前、01-02 在 01-01 之前）",
      tl.find("## " + D3) < tl.find("## " + D2) < tl.find("## " + D1),
      (tl.find("## " + D3), tl.find("## " + D2), tl.find("## " + D1)))
_missing = [i for i in range(1, 13) if ("具体做了什么 %d" % i) not in tl]
check("TIMELINE.md：当天前 12 条工作都要在（不再只取前 5 行）", not _missing, _missing)
check("TIMELINE.md：条目被截断时告知「还有几条」", "还有 2 条" in tl,
      [ln for ln in tl.splitlines() if "还有" in ln][:2])
check("TIMELINE.md：账本口径标为「路由派发」而不是含糊的「技能调用」",
      "路由派发" in tl, None)
check("TIMELINE.md：他机流水也计入（私有库是多端的）",
      "操作流水 3 条" in tl, [ln for ln in tl.splitlines() if "操作流水" in ln][:2])
check("TIMELINE.md：无账本的日期不显示「0 次」冒充真实读数", "| 0 次 |" not in tl, None)

# 8) 幂等：同数据再生成，除时间戳行外一致
def _strip_ts(s):
    return "\n".join(ln for ln in s.splitlines() if not ln.startswith("生成时间："))


check("TIMELINE.md：同数据幂等（除时间戳）", _strip_ts(tl) == _strip_ts(
    pr.build_timeline().read_text(encoding="utf-8")), None)

# 8.5) 明细展开上限：更早的日期只留表格行（规则写在表头，不是静默丢数据）
BIG = Path(tempfile.mkdtemp(prefix="pr_big_"))
(BIG / "memory" / "daily").mkdir(parents=True)
_days20 = ["2026-02-%02d" % i for i in range(1, 21)]
for _i, _d in enumerate(_days20, 1):
    (BIG / "memory" / "daily" / ("%s.md" % _d)).write_text(
        "[id:%08x] [%s] 第 %s 天的工作\n§\n" % (_i, _d, _d), encoding="utf-8")
_saved_mem = os.environ["AUTO_SKILLS_MEMORY_DIR"]
os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(BIG / "memory")
try:
    _big = pr.build_timeline().read_text(encoding="utf-8")
finally:
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = _saved_mem
_sec = [d for d in _days20 if ("## " + d) in _big]
check("TIMELINE.md：明细只展开最近 %d 天" % pr._DETAIL_DAYS,
      len(_sec) == pr._DETAIL_DAYS, _sec)
check("TIMELINE.md：更早的日期仍在表格里（不是丢数据）",
      all(("| " + d + " |") in _big for d in _days20),
      [d for d in _days20 if ("| " + d + " |") not in _big])
check("TIMELINE.md：表头写明「明细只展开最近 N 天」这条规则",
      "只展开最近" in _big, _big.splitlines()[3][:80])

# 9) 硬链改道必须被拒（NTFS 上无管理员也能建硬链，写进去等于写到层外文件）
_victim = TMP / "victim.txt"
_victim.write_text("ORIGINAL", encoding="utf-8")
_tl_path = TMP / "TIMELINE.md"
_tl_path.unlink()
os.link(str(_victim), str(_tl_path))
_refused = pr.build_timeline()
check("落点围栏：TIMELINE.md 被换成硬链时拒绝写入", _refused is None, _refused)
check("落点围栏：被拒后层外文件内容未被改写",
      _victim.read_text(encoding="utf-8") == "ORIGINAL", _victim.read_text(encoding="utf-8")[:40])
_tl_path.unlink()
pr.build_timeline()

# 10) 真实记忆层未被污染（比内容哈希，不是只比文件名）
_real_after = {n: _digest(p) for n, p in REAL_DOCS.items()}
_real_names_after = sorted(p.name for p in REAL_MEM.glob("*")) if REAL_MEM.exists() else []
check("隔离：真实 .evolution/{PROJECT,TIMELINE}.md 内容未被改写", _real_before == _real_after,
      {k: (_real_before[k], _real_after[k]) for k in _real_before if _real_before[k] != _real_after[k]})
check("隔离：真实防污染比对确实比到了文件（两边都不是 None，否则本条恒绿）",
      all(v is not None for v in _real_before.values()), _real_before)
_real_notice_after = (_digest(REAL_NOTICE),
                      REAL_NOTICE.stat().st_mtime_ns if REAL_NOTICE.exists() else None)
check("隔离：真实提醒状态文件（%LOCALAPPDATA%）未被改写（比内容哈希 + mtime，不只看存在）",
      _real_notice_after == _real_notice_before,
      (str(REAL_NOTICE), _real_notice_before, _real_notice_after))
check("隔离：真实 .evolution/memory 顶层清单未变", _real_names_before == _real_names_after,
      set(_real_names_after) ^ set(_real_names_before))
check("隔离：真实 .evolution 未被写入提醒状态文件",
      REAL_DIAG.exists() == _real_diag_before, str(REAL_DIAG))

# 11) 建库全链路：先写文件 → 首次提交 → 再建远端 → 再推送（干净根目录，bare 当远端，gh 用桩）
#
# `gh` 的桩不能用 .cmd 放进 PATH：Windows 的 CreateProcess 只找 .exe/.com，
# 找不到就继续沿 PATH 找到**真实的** gh.exe（实测会真去 GitHub 建库并返回
# "Name already exists on this account"）。所以在进程内替换 `pr._run` 里 gh 那一支，
# 顺带断言「调 gh 时仓库里已经有提交」——这正是 B1 那条硬伤的判据。
INIT = Path(tempfile.mkdtemp(prefix="pr_init_"))
(INIT / "memory" / "daily").mkdir(parents=True)
(INIT / "memory" / "daily" / ("%s.md" % D1)).write_text(
    "[id:aaaabbbb] [%s] 在干净目录里做了一次工作\n§\n" % D1, encoding="utf-8")
BARE2 = Path(tempfile.mkdtemp(prefix="pr_bare_")) / "remote.git"
_git(Path(tempfile.gettempdir()), "init", "--bare", str(BARE2))

_saved_env = {k: os.environ.get(k) for k in ("AUTO_SKILLS_MEMORY_DIR", "AUTO_SKILLS_NOTICE_STATE")}
os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(INIT / "memory")
os.environ["AUTO_SKILLS_NOTICE_STATE"] = str(NOTICE_DIR / "private-repo-notice-init")
_saved_run = pr._run
_saved_gh = pr.gh_available
_gh_calls = []


def _stub_run(cmd, cwd):
    if cmd and cmd[0] == "gh":
        head_ok = _git(cwd, "rev-parse", "--verify", "HEAD").returncode == 0
        _gh_calls.append((list(cmd[1:]), head_ok))
        if not head_ok:
            return 1, "", "--push enabled but no commits found"
        _git(cwd, "remote", "add", "origin", str(BARE2))
        return 0, str(BARE2), ""
    return _saved_run(cmd, cwd)


try:
    pr._run = _stub_run
    pr.gh_available = lambda: True
    r_init = pr.init(consent=True)
    r_again = pr.init(consent=True)
finally:
    pr._run = _saved_run
    pr.gh_available = _saved_gh
    for k, v in _saved_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v

check("init 全链路：建立成功且推送成功",
      r_init.get("created") is True and r_init.get("pushed") is True, r_init)
check("init 全链路：成功时不留 error", r_init.get("error") is None, r_init.get("error"))
check("init 全链路：调 gh 时仓库已有提交（先提交后建远端）",
      bool(_gh_calls) and all(ok for _a, ok in _gh_calls), _gh_calls)
_bare_files = _git(BARE2, "ls-tree", "-r", "--name-only", "refs/heads/main").stdout
check("init 全链路：远端真的有内容（根目录 PROJECT.md 与 TIMELINE.md）",
      "PROJECT.md" in _bare_files and "TIMELINE.md" in _bare_files, _bare_files[:300])
check("init 全链路：私有库自带 .gitignore 且忽略运行期状态",
      (INIT / ".gitignore").exists()
      and ".private-repo-notice" in (INIT / ".gitignore").read_text(encoding="utf-8"),
      (INIT / ".gitignore").read_text(encoding="utf-8")[:120] if (INIT / ".gitignore").exists() else "")
check("init 全链路：提醒状态文件没有被提交进去",
      ".private-repo-notice" not in _git(INIT, "ls-files").stdout,
      _git(INIT, "ls-files").stdout[:200])
check("init 幂等：已配置远端时不再建库、仍如实报推送成功",
      r_again.get("created") is True and r_again.get("pushed") is True, r_again)
check("init 幂等：第二次没有再调 gh",
      len(_gh_calls) == 1, _gh_calls)

# 11.5) 提交面遵循 sync 开关：关闭时 memory/ 不进私有库，两份入口文档照常入（在根目录）
INIT2 = Path(tempfile.mkdtemp(prefix="pr_init2_"))
(INIT2 / "memory" / "daily").mkdir(parents=True)
(INIT2 / "memory" / "daily" / ("%s.md" % D1)).write_text("[id:ccccdddd] [%s] 只在本地\n§\n" % D1,
                                                         encoding="utf-8")
BARE3 = Path(tempfile.mkdtemp(prefix="pr_bare3_")) / "remote.git"
_git(Path(tempfile.gettempdir()), "init", "--bare", str(BARE3))
_saved_run2, _saved_gh2 = pr._run, pr.gh_available
_saved_sync = pr._sync_enabled


def _stub_run2(cmd, cwd):
    if cmd and cmd[0] == "gh":
        _git(cwd, "remote", "add", "origin", str(BARE3))
        return 0, str(BARE3), ""
    return _saved_run2(cmd, cwd)


_saved_env2 = {k: os.environ.get(k) for k in ("AUTO_SKILLS_MEMORY_DIR", "AUTO_SKILLS_NOTICE_STATE")}
os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(INIT2 / "memory")
os.environ["AUTO_SKILLS_NOTICE_STATE"] = str(NOTICE_DIR / "private-repo-notice-init2")
try:
    pr._run, pr.gh_available, pr._sync_enabled = _stub_run2, (lambda: True), (lambda: False)
    _r_off = pr.init(consent=True)
finally:
    pr._run, pr.gh_available, pr._sync_enabled = _saved_run2, _saved_gh2, _saved_sync
    for k, v in _saved_env2.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
_off_files = _git(BARE3, "ls-tree", "-r", "--name-only", "refs/heads/main").stdout
check("init（sync 关闭）：两份入口文档仍进私有库",
      _r_off.get("pushed") is True and "PROJECT.md" in _off_files and "TIMELINE.md" in _off_files,
      (_r_off, _off_files[:200]))
check("init（sync 关闭）：memory/ 不进私有库（与 sync_evolution 同一 pathspec 口径）",
      "memory/" not in _off_files, _off_files[:300])

# 12) 接入点与 CLI 的退出码（pushed=False 必须非零）
_saved_init = pr.init
try:
    pr.init = lambda **kw: {"created": True, "reason": "created", "pushed": False, "error": "boom"}
    rc_unpushed = pr._cli(["init", "--yes"])
    pr.init = lambda **kw: {"created": True, "reason": "created", "pushed": True, "error": None}
    rc_pushed = pr._cli(["init", "--yes"])
    pr.init = lambda **kw: {"created": False, "reason": "no-consent"}
    rc_noconsent = pr._cli(["init"])
finally:
    pr.init = _saved_init
check("CLI：created 但未推送 → 退出码非 0", rc_unpushed == 1, rc_unpushed)
check("CLI：created 且已推送 → 退出码 0", rc_pushed == 0, rc_pushed)
check("CLI：未同意 → 退出码 0（不是错误，只是没做）", rc_noconsent == 0, rc_noconsent)

_proc = subprocess.run([sys.executable, str(SCRIPTS / "private_repo.py"), "status"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
try:
    _parsed = json.loads(_proc.stdout)
    ok_cli = _parsed.get("configured") is not None
except Exception:
    ok_cli = False
check("CLI：status 输出合法 JSON 且退出码 0", ok_cli and _proc.returncode == 0,
      (_proc.returncode, _proc.stdout[:120]))

# 13) wizard 接入点：未推送时不许说「已建立并推送」，且必须非零退出、不落进 run_auto_setup
import wizard_setup as wz  # noqa: E402

_called = {"auto": False}
_saved_ras = wz.run_auto_setup


def _fake_ras(*a, **kw):
    _called["auto"] = True


_saved_argv = sys.argv[:]
_wz_stdout, _wz_stderr = io.StringIO(), io.StringIO()
_wz_rc = None
try:
    wz.run_auto_setup = _fake_ras
    pr.init = lambda **kw: {"created": True, "reason": "created", "pushed": False, "error": "boom"}
    sys.argv = ["wizard_setup.py", "--init-private-repo"]
    with redirect_stdout(_wz_stdout), redirect_stderr(_wz_stderr):
        try:
            _wz_rc = wz.main()
        except SystemExit as e:
            _wz_rc = e.code
except Exception as e:
    _wz_stderr.write("EXC %s" % e)
finally:
    wz.run_auto_setup = _saved_ras
    pr.init = _saved_init
    sys.argv = _saved_argv
check("wizard：未推送时不说「已建立并推送」",
      "已建立并推送" not in _wz_stdout.getvalue(), _wz_stdout.getvalue()[:200])
check("wizard：失败信息走 stderr 且给出下一步",
      "未推送" in _wz_stderr.getvalue() and "重跑" in _wz_stderr.getvalue(),
      _wz_stderr.getvalue()[:200])
check("wizard：未推送时退出码非 0", _wz_rc in (1, "1"), (_wz_rc, _wz_stderr.getvalue()[:120]))
check("wizard：不为建库顺手跑 run_auto_setup（不越权改配置/同步宿主）",
      _called["auto"] is False, _called)

# 13.5) r67 追加：dry-run 不必先同意 / 空日报不冒充条目 / 坏 jsonl 不崩 / 入口退出码
_dry_nc = pr.init(consent=False, dry_run=True)
check("init dry-run：不需要先同意也能看到计划（文档里就是这么用的）",
      _dry_nc.get("reason") == "dry-run" and len(_dry_nc.get("plan") or []) >= 5, _dry_nc)

(MEM / "daily" / "2026-01-04.md").write_text("# 只有标题，没有正文\n", encoding="utf-8")
_tl2 = pr.build_timeline().read_text(encoding="utf-8")
check("TIMELINE.md：只有标题的空日报不冒充「1 条」",
      "| 2026-01-04 | （当天没有记录） |" in _tl2 and "## 2026-01-04" not in _tl2,
      [ln for ln in _tl2.splitlines() if "2026-01-04" in ln][:2])
(MEM / "daily" / "2026-01-04.md").unlink()

# 只有标记行、没有正文的条目：不能占「共 N 条」的名额（否则表格说有 3 条、明细只列 2 条）
(MEM / "daily" / "2026-01-05.md").write_text(
    "[id:11112222] [2026-01-05] 有正文的一条\n§\n"
    "[id:33334444] [2026-01-05]\n§\n"
    "[id:55556666] [2026-01-05] 有正文的第二条\n§\n", encoding="utf-8")
_tl4 = pr.build_timeline().read_text(encoding="utf-8")
_row4 = [ln for ln in _tl4.splitlines() if ln.startswith("| 2026-01-05 ")]
check("TIMELINE.md：只有标记没有正文的条目不占「共 N 条」名额",
      bool(_row4) and "共 2 条" in _row4[0], _row4[:1])
check("TIMELINE.md：标记行不会把正文挤掉（两条正文都在明细里）",
      "有正文的一条" in _tl4 and "有正文的第二条" in _tl4, None)
(MEM / "daily" / "2026-01-05.md").unlink()

(TMP / "stats" / "skill-usage-broken.jsonl").write_text("null\n[]\n42\n", encoding="utf-8")
try:
    _tl3 = pr.build_timeline().read_text(encoding="utf-8")
    _bad_jsonl_ok = True
except Exception as _e:
    _tl3, _bad_jsonl_ok = "", "EXC %s" % _e
check("TIMELINE.md：stats 里有非对象 JSON 行（null/[]/数字）也不崩", _bad_jsonl_ok is True, _bad_jsonl_ok)
(TMP / "stats" / "skill-usage-broken.jsonl").unlink()

_wz_dry = subprocess.run([sys.executable, str(SCRIPTS / "wizard_setup.py"),
                          "--init-private-repo", "--dry-run"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace",
                         env={**os.environ, "AUTO_SKILLS_MEMORY_DIR": str(MEM)})
check("wizard CLI：--init-private-repo --dry-run 可跑（选项存在）且 rc=0、打印计划",
      _wz_dry.returncode == 0 and "计划" in (_wz_dry.stdout + _wz_dry.stderr),
      (_wz_dry.returncode, _wz_dry.stdout[-200:], _wz_dry.stderr[-200:]))

_wz_fail = subprocess.run([sys.executable, str(SCRIPTS / "wizard_setup.py"), "--init-private-repo"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env={**os.environ, "AUTO_SKILLS_MEMORY_DIR": "relative-not-allowed"})
check("wizard CLI：私有库建失败时进程退出码非 0（不再被 __main__ 吞掉）",
      _wz_fail.returncode == 1, (_wz_fail.returncode, _wz_fail.stderr[-200:]))

# 13.6) 迁到私有库根目录后：junction 必须被拦、旧位置副本必须清掉
JUNC = Path(tempfile.mkdtemp(prefix="pr_junc_"))
_tgt = JUNC / "real" / "memory"
_tgt.mkdir(parents=True)
_link = JUNC / "vault" / "memory"
_link.parent.mkdir(parents=True)
_mk = subprocess.run(["cmd", "/c", "mklink", "/J", str(_link), str(_tgt)],
                     capture_output=True, text=True)
_saved_mem2 = os.environ["AUTO_SKILLS_MEMORY_DIR"]
os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(_link)
try:
    _why_link = pr.unsafe_root_reason()
finally:
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = _saved_mem2
if _mk.returncode == 0:
    check("unsafe_root：记忆层是 junction 时拒绝建库（要在 resolve 之前查词法路径）",
          _why_link is not None and "链接" in str(_why_link), _why_link)
else:
    check("unsafe_root：junction 判据（本机无法建 junction，SKIP 不算通过）", False, _mk.stderr[:120])

(MEM / "PROJECT.md").write_text("stale-copy", encoding="utf-8")
pr.build_project()
check("迁移：旧位置 memory/PROJECT.md 会被清掉（不留静默过期副本）",
      not (MEM / "PROJECT.md").exists(), (MEM / "PROJECT.md").exists())

# 14) auto_router 提醒只在真派发时触发（--list / --help 不写状态文件）
_ar_src = (SCRIPTS / "auto_router.py").read_text(encoding="utf-8")
_pos_main = _ar_src.index("def main():")
_pos_list = _ar_src.index("if args.list:", _pos_main)
_pos_notice = _ar_src.index("notice_if_unconfigured", _pos_main)
_pos_plan = _ar_src.index("plan = build_smart_plan", _pos_main)
check("router：提醒调用在 --list 分支之后、build_smart_plan 之前（看一眼帮助不写盘）",
      _pos_list < _pos_notice < _pos_plan, (_pos_list, _pos_notice, _pos_plan))

# 15) 私有库 .gitignore 清单单一来源 + 链接守卫
import sync_evolution as _se

_src_lines = tuple(getattr(_se, "GITIGNORE_LINES", ()) or ())
_use_lines = tuple(pr._runtime_ignore())
_core = [ln.strip() for ln in _src_lines if ln.strip() and not ln.strip().startswith("#")]
_have = {ln.strip() for ln in _use_lines}
_lost = [ln for ln in _core if ln not in _have]
_saved_lines = _se.GITIGNORE_LINES
try:
    _se.GITIGNORE_LINES = ("__dyn_probe__",)
    _dyn_ok = tuple(pr._runtime_ignore()[:1]) == ("__dyn_probe__",)
finally:
    _se.GITIGNORE_LINES = _saved_lines
check("gitignore：清单是**运行时取自** sync_evolution（写死抄本在这里变红）", _dyn_ok, _dyn_ok)
check("gitignore：private_repo 的运行期清单非空（否则上面两条不具判别力）",
      bool(_src_lines) and bool(_use_lines), (len(_src_lines), len(_use_lines)))
check("gitignore：sync_evolution 的每一项都在 private_repo 的清单里（漏一项就会被他机提交）",
      not _lost, _lost)
check("gitignore：private_repo 自己的两项仍在（提醒状态 + agy 日志）",
      ".private-repo-notice*" in _have and "agy_review.log" in _have, sorted(_have))

# 链接守卫：.gitignore 被换成硬链时不得写入（写进去等于写层外）
LINK = TMP / "linkguard"
LINK.mkdir(parents=True, exist_ok=True)
_victim = TMP / "victim.txt"
_victim.write_text("ORIGINAL", encoding="utf-8")
_link_ok = True
try:
    if (LINK / ".gitignore").exists() or (LINK / ".gitignore").is_symlink():
        (LINK / ".gitignore").unlink()
    os.link(str(_victim), str(LINK / ".gitignore"))
except OSError as e:
    _link_ok = False
    print("   (本机无法建硬链，SKIP 不算通过：%s)" % e)
if _link_ok:
    pr._ensure_gitignore(LINK)
    check("gitignore：.gitignore 是硬链时**不写入**（受害者文件内容不变）",
          _victim.read_text(encoding="utf-8") == "ORIGINAL",
          _victim.read_text(encoding="utf-8")[:80])
    check("gitignore：拒绝写入后仍保持链接形态（没被替换成普通文件）",
          os.stat(str(LINK / ".gitignore")).st_nlink > 1,
          os.stat(str(LINK / ".gitignore")).st_nlink)
else:
    check("gitignore：链接守卫（本机无法建硬链，SKIP 不算通过）", False, "no hardlink")

# 16) agy 第 68 轮回归：输出路径、broken 退出码、init 中止、拒写不删旧副本
import wizard_setup as wz2  # noqa: E402

_saved_init = pr.init
pr.init = lambda **k: {"created": True, "reason": "created",
                       "remote": "https://example.invalid/x.git",
                       "committed": True, "pushed": True, "error": None}
_buf3 = io.StringIO()
_saved_argv0 = sys.argv
sys.argv = ["wizard_setup.py", "--init-private-repo"]
try:
    with redirect_stdout(_buf3):
        _rc_ok = wz2.main()
finally:
    sys.argv = _saved_argv0
    pr.init = _saved_init
_out3 = _buf3.getvalue()
check("wizard：成功输出指向 .evolution/PROJECT.md 与 TIMELINE.md（不是已删的 memory/ 旧路径）",
      _rc_ok == 0 and ".evolution/PROJECT.md" in _out3 and ".evolution/TIMELINE.md" in _out3
      and "memory/PROJECT.md" not in _out3 and "memory/TIMELINE.md" not in _out3,
      _out3.strip()[:200])

_saved_cd = wz2.check_deployment
wz2.check_deployment = lambda: [{"name": "BrokenAgent", "status": "broken", "dir": str(TMP)}]
_saved_argv = sys.argv
sys.argv = ["wizard_setup.py", "--check-deploy"]
try:
    _rc_broken = 0
    try:
        wz2.main()
    except SystemExit as _e:
        _rc_broken = int(_e.code or 0)
finally:
    sys.argv = _saved_argv
    wz2.check_deployment = _saved_cd
check("--check-deploy：链接失效（broken）必须 exit 非 0（README 承诺过）", _rc_broken != 0, _rc_broken)

_MEM3 = TMP / "mem3" / "memory"   # 独占父目录：否则 private_root 会指到 TMP，撞上别的用例写过的 TIMELINE
os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(_MEM3)
_saved_mbc = pr._members_by_category
pr._members_by_category = lambda: {}
try:
    _root3 = pr.private_root()
    _r_empty = pr.init(consent=True)
finally:
    pr._members_by_category = _saved_mbc
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(MEM)
check("init：成员表为空时**立即中止**，不留下 TIMELINE（不提交半成品仓库）",
      _r_empty.get("reason") == "members-empty" and not (_root3 / "TIMELINE.md").exists(),
      (_r_empty.get("reason"), str(_root3 / "TIMELINE.md")))

_MEM4 = TMP / "mem4" / "memory"   # 独占父目录：不撞 MEM 的父目录（否则会写进上一个用例留下的硬链）
_MEM4.mkdir(parents=True, exist_ok=True)
(_MEM4 / "PROJECT.md").write_text("legacy-proj", encoding="utf-8")
(_MEM4 / "TIMELINE.md").write_text("legacy-tl", encoding="utf-8")
os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(_MEM4)
_v4 = TMP / "v4.txt"
_v4.write_text("KEEP4", encoding="utf-8")
_root4 = pr.private_root()
_root4.mkdir(parents=True, exist_ok=True)
_t4 = _root4 / "TIMELINE.md"
if _t4.exists() or _t4.is_symlink():
    _t4.unlink()
os.link(str(_v4), str(_t4))
_r4 = pr.build_timeline()
os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(MEM)
check("落点被拒时**不先删旧副本**（先删后写会让用户手里一份都不剩）",
      _r4 is None and (_MEM4 / "PROJECT.md").exists() and (_MEM4 / "TIMELINE.md").exists(),
      (_r4, (_MEM4 / "PROJECT.md").exists(), (_MEM4 / "TIMELINE.md").exists()))
check("落点被拒时受害者文件仍是原内容", _v4.read_text(encoding="utf-8") == "KEEP4", _v4.read_text()[:40])

# 17) junction 落点 / 脏账本行 / 大写 hex 与 [git 分支] 标记
os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(TMP / "mem5" / "memory")
_root5 = pr.private_root()
_root5.mkdir(parents=True, exist_ok=True)
_dir5 = _root5 / "sub"      # 必须指到**库内**子目录：指到根外时父目录检查就会拦住，
_dir5.mkdir(parents=True, exist_ok=True)   # 那样这条判据就测不到「junction 未被识别」这个缺陷
_j5 = _root5 / "PROJECT.md"
if _j5.exists() or _j5.is_symlink():
    _j5.unlink()
_mk5 = subprocess.run(["cmd", "/c", "mklink", "/J", str(_j5), str(_dir5)],
                      capture_output=True, text=True)
if _mk5.returncode == 0:
    check("落点：junction 指向目录时必须拒绝（Path.is_symlink 对 junction 恒 False）",
          pr._repo_target("PROJECT.md") is None, str(pr._repo_target("PROJECT.md")))
    _bj5 = pr.build_project()
    check("落点：junction 被拒后 build_project 返回 None 而不是抛异常", _bj5 is None, repr(_bj5))
    _j5.rmdir()          # 只删 junction 本身，目标目录留
else:
    check("落点：junction 判据（本机无法建 junction，SKIP 不算通过）", False, _mk5.stderr[:100])
os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(MEM)

_side = MEM.parent / "stats"
_side.mkdir(parents=True, exist_ok=True)
_bad = _side / "skill-usage-bad.jsonl"
_bad.write_text('{"ts": "2026-01-09T10:00:00", "skills": 42}\n', encoding="utf-8")
try:
    _tl3 = pr.build_timeline()
    _err3 = None
except Exception as _e3:                      # 不许让一行脏数据把整份套件崩掉
    _tl3, _err3 = None, "%s: %s" % (type(_e3).__name__, _e3)
_tl3t = _tl3.read_text(encoding="utf-8") if _tl3 else ""
check("TIMELINE.md：账本的 skills 写成数字时不崩（一行脏数据不能拖垮整份时间线）",
      _tl3 is not None and "2026-01-09" in _tl3t, _err3 or (_tl3, _tl3t[:80]))
_bad.unlink()

(MEM / "daily" / "2026-01-10.md").write_text(
    "[id:AABBCCDD] [2026-01-10] [git dev]\n§\n[id:00112233] [2026-01-10] 真实正文\n",
    encoding="utf-8")
_tl4 = pr.build_timeline()
_tl4t = _tl4.read_text(encoding="utf-8") if _tl4 else ""
check("TIMELINE.md：大写 hex 与 [git 分支] 标记都不冒充正文首行",
      "真实正文" in _tl4t and "[id:AABBCCDD]" not in _tl4t and "[git dev]" not in _tl4t,
      [ln for ln in _tl4t.splitlines() if "2026-01-10" in ln][:3])
(MEM / "daily" / "2026-01-10.md").unlink()

# 18) .gitignore 被换成链接时 init 必须中止（不再「拒写但照样提交」）
os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(TMP / "mem6" / "memory")
_root6 = pr.private_root()
_root6.mkdir(parents=True, exist_ok=True)
_v6 = TMP / "v6.txt"
_v6.write_text("KEEP6", encoding="utf-8")
_g6 = _root6 / ".gitignore"
if _g6.exists() or _g6.is_symlink():
    _g6.unlink()
os.link(str(_v6), str(_g6))
try:
    _r6 = pr.init(consent=True)
finally:
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(MEM)
check("init：.gitignore 是链接时拒绝建库（否则运行期状态会被一起提交）",
      _r6.get("reason") == "gitignore-unsafe" and _v6.read_text(encoding="utf-8") == "KEEP6",
      (_r6.get("reason"), _v6.read_text(encoding="utf-8")[:20]))

# 19) 旧副本按文件清 / 内容齐全的硬链 .gitignore / 计划顺序 / --deploy 重建失败
os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(TMP / "mem7" / "memory")
_root7 = pr.private_root()
_root7.mkdir(parents=True, exist_ok=True)
_mem7 = Path(os.environ["AUTO_SKILLS_MEMORY_DIR"])
_mem7.mkdir(parents=True, exist_ok=True)
(_mem7 / "PROJECT.md").write_text("old-proj", encoding="utf-8")
(_mem7 / "TIMELINE.md").write_text("old-tl", encoding="utf-8")
_v7 = TMP / "v7.txt"
_v7.write_text("KEEP7", encoding="utf-8")
_t7 = _root7 / "TIMELINE.md"
if _t7.exists() or _t7.is_symlink():
    _t7.unlink()
os.link(str(_v7), str(_t7))
_p7 = pr.build_project()
check("旧副本按文件清：PROJECT 写成功后**不得**删掉旧 TIMELINE（否则 TIMELINE 失败时两份全没）",
      _p7 is not None and (_mem7 / "TIMELINE.md").exists()
      and not (_mem7 / "PROJECT.md").exists(),
      (_p7, (_mem7 / "TIMELINE.md").exists(), (_mem7 / "PROJECT.md").exists()))
_r7 = pr.build_timeline()
check("旧副本按文件清：TIMELINE 被拒时旧 TIMELINE 仍在",
      _r7 is None and (_mem7 / "TIMELINE.md").exists(), _r7)
_t7.unlink()
os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(MEM)

_root8 = TMP / "root8"
_root8.mkdir(parents=True, exist_ok=True)
_g8 = _root8 / ".gitignore"
_ext8 = TMP / "ext8.txt"
_ext8.write_text("\n".join(pr._runtime_ignore()) + "\n", encoding="utf-8")
if _g8.exists() or _g8.is_symlink():
    _g8.unlink()
os.link(str(_ext8), str(_g8))
_g8_rc = pr._ensure_gitignore(_root8)
check("gitignore：**内容齐全**的硬链 .gitignore 也必须拒绝（守卫要在读内容之前）",
      _g8_rc is False and _ext8.read_text(encoding="utf-8").strip()
      == "\n".join(pr._runtime_ignore()).strip(), _g8_rc)

_plan7 = pr.init(dry_run=True).get("plan") or []
_i_git = next((i for i, x in enumerate(_plan7) if "git init" in x), -1)
_i_doc = next((i for i, x in enumerate(_plan7) if "写 PROJECT.md" in x), -1)
check("dry-run 计划顺序与 init 一致（git init 在写 PROJECT/TIMELINE 之前）",
      0 <= _i_git < _i_doc, _plan7[:4])

_saved_apl = (wz2.KNOWN_AGENT_PATHS, wz2.build_dist, wz2.link_agents, sys.argv)
_saved_cd2 = wz2.check_deployment
_state = {"n": 0}


_pb21 = TMP / "pb21"
_pb21.mkdir(parents=True, exist_ok=True)
_mklink_pre = subprocess.run(["cmd", "/c", "mklink", "/J", str(_pb21 / "auto-skills"),
                              str(TMP / "gone21")], capture_output=True)


def _cd_stateful(verbose=True, **_kw):
    _state["n"] += 1
    # 两个根：PA 的旧链接删不掉（路径不存在→unlink 抛错），PB 的能删掉。
    # 删不掉的根会被剔除出 link_agents（N3），所以必须另有一个根让 link_agents
    # 真的被调用，否则「错误是 extend 不是覆盖」这条断言无从成立。
    st = "broken" if _state["n"] == 1 else "missing"
    return [{"name": "PA", "status": st, "path": str(TMP / "pa")},
            {"name": "PB", "status": st, "path": str(_pb21 / "auto-skills")}]


wz2.KNOWN_AGENT_PATHS = [("PA", TMP / "pa")]
wz2.build_dist = lambda: TMP / "dist_pa"
wz2.link_agents = lambda **k: {"linked": [], "copied": [], "skipped": [], "errors": ["PA: boom"]}
wz2.check_deployment = _cd_stateful
sys.argv = ["wizard_setup.py", "--deploy"]
try:
    _rc_dep = 0
    _buf_dep = io.StringIO()
    try:
        with redirect_stdout(_buf_dep):
            wz2.main()
    except SystemExit as _e:
        _rc_dep = int(_e.code or 0)
    _out_dep = _buf_dep.getvalue()
finally:
    (wz2.KNOWN_AGENT_PATHS, wz2.build_dist, wz2.link_agents, sys.argv) = _saved_apl
    wz2.check_deployment = _saved_cd2
check("--deploy：重建链接失败必须 exit 非 0（失败目标会变成 missing，只看状态查不出来）",
      _rc_dep != 0, _rc_dep)
# 光有 rc≠0 不够：本轮实测那条 rc 可能来自「path 不存在 → unlink 抛 FileNotFoundError」，
# 把 res['errors'] 整个丢掉也照样非 0（agy 第 72 轮指出）。必须两条错误同时出现，
# 才能证明 `_repair_errors.extend(...)` 是累加而不是覆盖。
check("--deploy：rmdir/unlink 失败与 link_agents 错误必须**同时**出现在输出里（extend 不覆盖）",
      ("PA: boom" in _out_dep) and ("无法移除" in _out_dep), _out_dep[-200:])

# 20) --deploy 的三种失败路径 + init 不先动磁盘
def _run_wz(argv, rows_fn, **patches):
    """跑一次 wizard_setup.main()，返回 (rc, stdout)；patches 里的键在跑完后恢复。"""
    # KNOWN_AGENT_PATHS 必须默认隔离：它是「真实宿主目录」清单，漏隔离会让测试
    # 直接改写用户机器上的 7 个 Agent 根（本轮实测把快照里的 .evolution 链接弄没了，
    # 靠 _test_deploy_guards 抓到、再用 --deploy 修回）。
    patches = dict(patches)
    patches.setdefault("KNOWN_AGENT_PATHS", [("Isolated", TMP / "iso_agent")])
    saved = {k: getattr(wz2, k) for k in patches}
    saved_cd = wz2.check_deployment
    saved_argv = sys.argv
    wz2.check_deployment = rows_fn
    for k, v in patches.items():
        setattr(wz2, k, v)
    sys.argv = ["wizard_setup.py"] + argv
    buf = io.StringIO()
    try:
        rc = 0
        try:
            with redirect_stdout(buf):
                wz2.main()
        except SystemExit as e:
            rc = int(e.code or 0)
    finally:
        sys.argv = saved_argv
        wz2.check_deployment = saved_cd
        for k, v in saved.items():
            setattr(wz2, k, v)
    return rc, buf.getvalue()


def _rows_broken_then_ok(**_kw):
    return [{"name": "PA", "status": "broken", "path": str(TMP / "pa")}]


_calls = {"link": 0}


def _link_stub(**k):
    _calls["link"] += 1
    return {"linked": ["PA"], "copied": [], "skipped": [], "errors": []}


_rc_copy, _out_copy = _run_wz(["--deploy", "--mode", "copy"], _rows_broken_then_ok,
                              link_agents=_link_stub, build_dist=lambda: TMP / "dist_pa")
check("--deploy --mode copy：失效链接不修复（不建链接、也不改写副本根）",
      _calls["link"] == 0, _calls)
check("--deploy --mode copy：有失效链接时如实失败（不冒充成功）", _rc_copy != 0, _rc_copy)


_kw_ok = {}


def _rows_ok(**_kw):
    _kw_ok.update(_kw)
    return [{"name": "PA", "status": "ok", "path": str(TMP / "pa")}]


def _deploy_stub(**_kw):
    wz2.CONNECT_FAILURES.append("PA: robocopy 返回 16")
    return {"connected": [], "purged": []}


_rc_fail, _out_fail = _run_wz(["--deploy"], _rows_ok, deploy_agents=_deploy_stub,
                              build_dist=lambda: TMP / "dist_pa")
check("--deploy：副本分发失败（CONNECT_FAILURES）必须计入退出码，且不再打印 [OK]",
      _rc_fail != 0 and "[OK] 已重新分发" not in _out_fail
      and _kw_ok.get("suppress_ok") is True, (_rc_fail, _kw_ok, _out_fail[-160:]))
wz2.CONNECT_FAILURES.remove("PA: robocopy 返回 16")

# --mode link 契约：链接失败不许静默回退复制
_pa = TMP / "pa_link"
_pa.mkdir(parents=True, exist_ok=True)
_saved_apl2 = wz2.KNOWN_AGENT_PATHS
_saved_run = wz2.subprocess.run


def _boom(*a, **k):
    raise subprocess.CalledProcessError(1, a[0] if a else "mklink")


_copy_calls = []
_saved_ca = wz2.connect_agents
_saved_bd = wz2.build_dist
wz2.KNOWN_AGENT_PATHS = [("PA", _pa)]
# build_dist 必须指到临时目录：link_agents 内部会重建快照，用真实快照跑这条判据
# 会把快照里指回真源的 .evolution 链接弄丢（本轮实测：deploy_guards 立刻红）。
wz2.build_dist = lambda: TMP / "dist_pa"
wz2.subprocess.run = _boom
wz2.connect_agents = lambda **k: (_copy_calls.append(k) or True)   # 复制会「成功」——所以只能靠「没调用」判
try:
    _res_link = wz2.link_agents(mode="link", agent_names=["PA"])
finally:
    wz2.KNOWN_AGENT_PATHS = _saved_apl2
    wz2.build_dist = _saved_bd
    wz2.subprocess.run = _saved_run
    wz2.connect_agents = _saved_ca
check("--mode link：链接失败**根本不尝试**复制回退（copied 为空、errors 非空、connect 未被调用）",
      _res_link["copied"] == [] and bool(_res_link["errors"]) and _copy_calls == [],
      (_res_link, _copy_calls))

# init 不得在成员表为空时留下磁盘痕迹
os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(TMP / "mem8" / "memory")
_saved_mbc8 = pr._members_by_category
pr._members_by_category = lambda: {}
try:
    _root8b = pr.private_root()
    _r8 = pr.init(consent=True)
finally:
    pr._members_by_category = _saved_mbc8
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(MEM)
check("init：成员表为空时**不先动磁盘**（不留 .git/.gitignore）",
      _r8.get("reason") == "members-empty" and not (_root8b / ".git").exists()
      and not (_root8b / ".gitignore").exists(),
      (_r8.get("reason"), (_root8b / ".git").exists(), (_root8b / ".gitignore").exists()))

# 21) rmdir/unlink 失败不被覆盖 / 副本分发限定范围 / link 失败还原 / init 不动盘 / reparse tag
_pa9 = TMP / "pa9"
(_pa9 / "auto-skills").mkdir(parents=True, exist_ok=True)
_rows9 = {"n": 0}


def _rows9_fn(**_kw):
    _rows9["n"] += 1
    st = "broken" if _rows9["n"] == 1 else "ok"
    return [{"name": "PA9", "status": st, "path": str(_pa9 / "auto-skills")}]


_rc9, _out9 = _run_wz(["--deploy"], _rows9_fn,
                      link_agents=lambda **k: {"linked": [], "copied": [], "skipped": [], "errors": []},
                      build_dist=lambda: TMP / "dist_pa")
check("--deploy：删不掉的失效链接必须让退出码非 0（错误不能被 res['errors'] 覆盖）",
      _rc9 != 0, (_rc9, _out9[-120:]))

_pa10 = TMP / "pa10"
# 必须带**对照组**：以前这里全是 ok 行，把 copy_roots 的过滤整个删掉也照样绿
# （agy 第 72 轮指出）。linked / missing / broken 三种都不得被顺手拷成副本。
_ok_rows = [{"name": n, "status": "ok", "path": str(_pa10 / n)} for n in ("PA1", "PA2")] + [
    {"name": "PA_LINK", "status": "linked", "path": str(_pa10 / "PA_LINK")},
    {"name": "PA_MISS", "status": "missing", "path": str(_pa10 / "PA_MISS")},
    {"name": "PA_BROKEN", "status": "broken", "path": str(_pa10 / "PA_BROKEN")},
]
_seen = {}


def _deploy_capture(**k):
    _seen.update(k)
    return {"connected": [], "purged": []}


_rc10, _ = _run_wz(["--deploy"], lambda **k: _ok_rows, deploy_agents=_deploy_capture,
                   build_dist=lambda: TMP / "dist_pa",
                   link_agents=lambda **k: {"linked": [], "copied": [], "skipped": [], "errors": []})
check("--deploy：副本分发只作用于 copy_roots（不许把链接根/missing 根顺手拷成副本）",
      _seen.get("agent_names") == ["PA1", "PA2"], _seen.get("agent_names"))

_pa11 = TMP / "pa11"
(_pa11 / "auto-skills").mkdir(parents=True, exist_ok=True)
(_pa11 / "auto-skills" / "SKILL.md").write_text("# keep me", encoding="utf-8")
_saved_apl3 = wz2.KNOWN_AGENT_PATHS
_saved_bd3 = wz2.build_dist
_saved_run3 = wz2.subprocess.run
_saved_ca3 = wz2.connect_agents
wz2.KNOWN_AGENT_PATHS = [("PA11", _pa11)]
wz2.build_dist = lambda: TMP / "dist_pa11"
wz2.connect_agents = lambda **k: True
wz2.subprocess.run = _boom
try:
    _res11 = wz2.link_agents(mode="link", agent_names=["PA11"])
finally:
    wz2.KNOWN_AGENT_PATHS = _saved_apl3
    wz2.build_dist = _saved_bd3
    wz2.subprocess.run = _saved_run3
    wz2.connect_agents = _saved_ca3
_bak11 = [p.name for p in _pa11.iterdir() if p.name.startswith(".auto-skills.bak")]
check("--mode link：链接失败后原副本必须还原（不留空位、不留 .auto-skills.bak-*）",
      (_pa11 / "auto-skills" / "SKILL.md").exists() and not _bak11,
      ((_pa11 / "auto-skills" / "SKILL.md").exists(), _bak11, _res11))

os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(TMP / "mem9" / "memory")
_saved_mbc9 = pr._members_by_category
pr._members_by_category = lambda: {}
try:
    _r9 = pr.init(consent=True)
finally:
    pr._members_by_category = _saved_mbc9
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(MEM)
check("init：成员表为空时连 mkdir 都不做（父目录不得被创建）",
      _r9.get("reason") == "members-empty" and not (TMP / "mem9").exists(),
      (_r9.get("reason"), (TMP / "mem9").exists()))

_probe9 = TMP / "probe_reparse.txt"
_probe9.write_text("x", encoding="utf-8")


class _St9:
    pass


_saved_lstat = os.lstat


def _fake_lstat(tag):
    def _l(_p):
        st = _St9()
        st.st_file_attributes = 0x400
        st.st_reparse_tag = tag
        return st
    return _l


try:
    os.lstat = _fake_lstat(0x9000001A)      # OneDrive 云占位
    _tag_cloud = pr._is_reparse_point(_probe9)
    os.lstat = _fake_lstat(0xA0000003)      # junction（IO_REPARSE_TAG_MOUNT_POINT）
    _tag_junction = pr._is_reparse_point(_probe9)
    os.lstat = _fake_lstat(0xA000000C)      # symlink（IO_REPARSE_TAG_SYMLINK）
    _tag_symlink = pr._is_reparse_point(_probe9)
finally:
    os.lstat = _saved_lstat
check("重解析点：云占位（0x9000xxxx）不算链接；junction(0xA0000003) 与 symlink(0xA000000C) 都算",
      _tag_cloud is False and _tag_junction is True and _tag_symlink is True,
      (_tag_cloud, _tag_junction, _tag_symlink))

# 22) agy 第 72 轮：robocopy 退出码 / 快照不完整 / 不打 [OK] / 悬空 junction / .git 链接 / 建链后失败还原
def _mklink(kind, link, target):
    return subprocess.run(["cmd", "/c", "mklink", kind, str(link), str(target)],
                          capture_output=True, text=True).returncode


# 22.1 robocopy 真失败必须进 CONNECT_FAILURES（真实 subprocess，不桩；旧实现经
#      powershell -Command 把 16 压成 1，于是「>=8 才算失败」是死代码）
_r109 = TMP / "root109"
_r109.mkdir(parents=True, exist_ok=True)
(_r109 / "auto-skills").write_text("占位文件：让 robocopy 无法当目录用", encoding="utf-8")
_saved_kap109 = wz2.KNOWN_AGENT_PATHS
_saved_setval109 = wz2.config_manager.set_value
wz2.KNOWN_AGENT_PATHS = [("Fake109", _r109)]
wz2.config_manager.set_value = lambda *a, **k: None      # 绝不写真实配置
try:
    wz2.CONNECT_FAILURES.clear()
    _got109 = wz2.connect_agents()
    _fail109 = list(wz2.CONNECT_FAILURES)
finally:
    wz2.KNOWN_AGENT_PATHS = _saved_kap109
    wz2.config_manager.set_value = _saved_setval109
    wz2.CONNECT_FAILURES.clear()
check("robocopy 真失败（目标被文件占位，rc=16）必须进 CONNECT_FAILURES，不得报「成功连接」",
      _got109 == [] and _fail109 == ["Fake109"], (_got109, _fail109))

# 22.2 快照不完整（build_dist 关键链接失败）时 --deploy 不许打 [OK]、必须 rc≠0
_saved_bdw = list(wz2.BUILD_DIST_WARNINGS)


def _bd_warn():
    wz2.BUILD_DIST_WARNINGS.append("快照 .evolution 未能指回真源: boom")
    return TMP / "dist_pa"


_pa13 = TMP / "pa13"
(_pa13 / "auto-skills").mkdir(parents=True, exist_ok=True)
_rc13, _out13 = _run_wz(["--deploy"],
                        lambda **k: [{"name": "PA13", "status": "linked", "path": str(_pa13 / "auto-skills")}],
                        build_dist=_bd_warn,
                        link_agents=lambda **k: {"linked": ["PA13"], "copied": [], "skipped": [], "errors": []})
wz2.BUILD_DIST_WARNINGS[:] = _saved_bdw
check("--deploy：分发快照关键链接失败（BUILD_DIST_WARNINGS）必须 rc≠0 且不打印任何 [OK]",
      _rc13 != 0 and "[OK] 全部根内容一致" not in _out13 and "[OK] 已重新分发" not in _out13,
      (_rc13, _out13[-200:]))

# 22.3 修复失败时 check_deployment 不得打印 [OK]（旧实现先打 [OK] 再 exit 1）
_pa14 = TMP / "pa14"
_pa14.mkdir(parents=True, exist_ok=True)
_mklink("/J", _pa14 / "auto-skills", TMP / "gone14")     # 失效链接，路径真实存在
_st14 = {"n": 0}
_kw14 = {}


def _rows14(**_kw):
    # 第一次必须给 broken 才会走 link_agents（修复路径）；末次给 ok 让它走到
    # check_deployment 的总结句 —— 旧实现在这里无条件打印 [OK]。
    _st14["n"] += 1
    _kw14.update(_kw)
    st = "broken" if _st14["n"] == 1 else "ok"
    return [{"name": "PA14", "status": st, "path": str(_pa14 / "auto-skills")}]


_rc14, _out14 = _run_wz(["--deploy"], _rows14,
                        build_dist=lambda: TMP / "dist_pa",
                        link_agents=lambda **k: {"linked": [], "copied": [], "skipped": [], "errors": ["PA14: mklink boom"]},
                        deploy_agents=lambda **k: {"connected": [], "purged": []})
check("--deploy：link_agents 失败时必须把 suppress_ok 传给 check_deployment（否则总结句会先打 [OK]）",
      _rc14 != 0 and _kw14.get("suppress_ok") is True
      and "[OK] 全部根内容一致" not in _out14,
      (_rc14, _kw14, _out14[-160:]))

# 上面用桩验的是「参数传下去了」；这条直接验真实 check_deployment 的行为，
# 否则整条链两头的桩各自自证，删掉 suppress_ok 分支也照样绿（本轮实测 M42 MISS）。
_miss20 = TMP / "miss20"
_miss20.mkdir(parents=True, exist_ok=True)
_saved_kap20 = wz2.KNOWN_AGENT_PATHS
wz2.KNOWN_AGENT_PATHS = [("ISO_MISS20", _miss20 / "skills")]
_buf20 = io.StringIO()
try:
    with redirect_stdout(_buf20):
        _rows20 = wz2.check_deployment(suppress_ok=True)
finally:
    wz2.KNOWN_AGENT_PATHS = _saved_kap20
_out20 = _buf20.getvalue()
check("check_deployment：没有 bad 行但调用方另有失败时（suppress_ok=True）必须不打 [OK]",
      "[OK] 全部根内容一致" not in _out20 and "尚未通过" in _out20,
      (_rows20, _out20[-160:]))

if os.name == "nt":
    # 22.4 祖先悬空 junction：init 必须拒绝，且**层外一个目录都不许建**
    _anc15 = TMP / "anc15"
    _ext15 = TMP / "ext15_missing"
    _mklink("/J", _anc15, _ext15)
    _saved_mem15 = os.environ.get("AUTO_SKILLS_MEMORY_DIR")
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(_anc15 / "vault" / "memory")
    try:
        _why15 = pr.unsafe_root_reason()
        _r15 = pr.init(consent=True)
    finally:
        os.environ["AUTO_SKILLS_MEMORY_DIR"] = _saved_mem15
    check("init：祖先目录是悬空 junction 时必须判 unsafe-root（否则会在链接目标处建出库）",
          bool(_why15) and _r15.get("reason") == "unsafe-root" and (not (_ext15 / "vault").exists()),
          (_why15, _r15.get("reason"), (_ext15 / "vault").exists()))

    # 22.5 记忆层本身是悬空 junction：status/init 不许抛异常（要能说出「根不安全」）
    _dj16 = TMP / "dj16"
    _mklink("/J", _dj16, TMP / "ext16_missing")
    _saved_mem16 = os.environ.get("AUTO_SKILLS_MEMORY_DIR")
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(_dj16)
    _errs16 = []
    try:
        _st16 = pr.status()
        _r16 = pr.init(consent=True)
        _rd16 = pr.init(dry_run=True)
    except Exception as _e:                                  # noqa: BLE001
        _errs16.append(repr(_e))
        _st16, _r16, _rd16 = {}, {}, {}
    finally:
        os.environ["AUTO_SKILLS_MEMORY_DIR"] = _saved_mem16
    check("status/init：记忆层是悬空 junction 时不许崩（返回 unsafe-root / unsafe_root 字段）",
          not _errs16 and bool(_st16.get("unsafe_root"))
          and _r16.get("reason") == "unsafe-root" and _rd16.get("reason") == "unsafe-root",
          (_errs16, _st16.get("unsafe_root"), _r16.get("reason")))

    # 22.6 .git 是 junction：必须拒绝（有效链接会把提交推送到外部仓库）
    _mem17 = TMP / "mem17" / "memory"
    _mem17.mkdir(parents=True, exist_ok=True)
    _extgit17 = TMP / "extgit17"
    _extgit17.mkdir(parents=True, exist_ok=True)
    _mklink("/J", TMP / "mem17" / ".git", _extgit17)
    _saved_mem17 = os.environ.get("AUTO_SKILLS_MEMORY_DIR")
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(_mem17)
    try:
        _why17 = pr.unsafe_root_reason()
    finally:
        os.environ["AUTO_SKILLS_MEMORY_DIR"] = _saved_mem17
    check("init：私有库的 .git 是链接/junction 时必须拒绝（否则提交写进链接目标）",
          bool(_why17), _why17)

# 22.7 link 建链成功后才失败：必须先清理本轮新建的链接、再还原原副本
_pa18 = TMP / "pa18"
(_pa18 / "auto-skills").mkdir(parents=True, exist_ok=True)
(_pa18 / "auto-skills" / "SKILL.md").write_text("# keep me", encoding="utf-8")
_dist18 = TMP / "dist_pa18"
_dist18.mkdir(parents=True, exist_ok=True)          # 故意没有 SKILL.md
_saved_kap18 = wz2.KNOWN_AGENT_PATHS
_saved_bd18 = wz2.build_dist
wz2.KNOWN_AGENT_PATHS = [("PA18", _pa18)]
wz2.build_dist = lambda: _dist18
try:
    _res18 = wz2.link_agents(mode="link", agent_names=["PA18"])
finally:
    wz2.KNOWN_AGENT_PATHS = _saved_kap18
    wz2.build_dist = _saved_bd18
_bak18 = [p.name for p in _pa18.iterdir() if p.name.startswith(".auto-skills.bak")]
_tgt18 = _pa18 / "auto-skills"
check("--mode link：建链后才发现 SKILL.md 缺失时，新建链接必须被清掉并还原原副本",
      (_tgt18 / "SKILL.md").exists() and not _bak18
      and not (os.path.lexists(str(_tgt18)) and wz2._is_junction(_tgt18)),
      ((_tgt18 / "SKILL.md").exists(), _bak18, wz2._is_junction(_tgt18), _res18))

# 22.8 build_dist 的关键链接失败必须被**记录**（只有 print 的话 --deploy 无从得知）
_root19 = TMP / "root19"
(_root19 / ".evolution").mkdir(parents=True, exist_ok=True)
(_root19 / "README.md").write_text("x", encoding="utf-8")
_saved_root19 = wz2.SKILL_ROOT
_saved_run19 = wz2.subprocess.run
_saved_bdw19 = list(wz2.BUILD_DIST_WARNINGS)


def _run19(cmd, *a, **k):
    if isinstance(cmd, list) and "/J" in cmd:          # 只让「把 .evolution 指回真源」失败
        raise subprocess.CalledProcessError(1, cmd)
    return _saved_run19(cmd, *a, **k)


wz2.SKILL_ROOT = _root19
wz2.subprocess.run = _run19
try:
    _dist19 = wz2.build_dist()
    _warn19 = list(wz2.BUILD_DIST_WARNINGS)
finally:
    wz2.SKILL_ROOT = _saved_root19
    wz2.subprocess.run = _saved_run19
    wz2.BUILD_DIST_WARNINGS[:] = _saved_bdw19
check("build_dist：.evolution 指回真源失败必须记进 BUILD_DIST_WARNINGS（不能只打印警告）",
      bool(_warn19) and "evolution" in " ".join(_warn19), _warn19)

# 23) agy 第 73 轮：auto 模式现场还原 / --link 计入快照警告 / 二次 build 刷新 / 非目录祖先 /
#     dry-run 过安全闸 / status 不读外部 remote / check-deploy 残留与 .evolution / 悬空链接
# 23.1 默认 mode="auto"：建链后校验失败也必须清理并还原（旧实现留下半残链接+`.bak-*`，
#      还把结果记成 copied 且 errors=[]）
_pa21 = TMP / "pa21"
(_pa21 / "auto-skills").mkdir(parents=True, exist_ok=True)
(_pa21 / "auto-skills" / "SKILL.md").write_text("# keep me", encoding="utf-8")
_dist21 = TMP / "dist_pa21"
_dist21.mkdir(parents=True, exist_ok=True)          # 故意没有 SKILL.md
_saved_kap21 = wz2.KNOWN_AGENT_PATHS
_saved_bd21 = wz2.build_dist
_saved_setval21 = wz2.config_manager.set_value
wz2.KNOWN_AGENT_PATHS = [("PA21", _pa21)]
wz2.build_dist = lambda: _dist21
wz2.config_manager.set_value = lambda *a, **k: None    # 绝不写真实配置
try:
    _res21 = wz2.link_agents(mode="auto", agent_names=["PA21"])
finally:
    wz2.KNOWN_AGENT_PATHS = _saved_kap21
    wz2.build_dist = _saved_bd21
    wz2.config_manager.set_value = _saved_setval21
_bak21 = [p.name for p in _pa21.iterdir() if p.name.startswith(".auto-skills.bak")]
_tgt21 = _pa21 / "auto-skills"
_is_link21 = _tgt21.is_symlink() or wz2._is_junction(_tgt21)
check("mode=auto：建链后失败必须清掉新建链接并还原原副本（不留 .bak、不留半残链接）",
      (_tgt21 / "SKILL.md").exists() and not _bak21 and not _is_link21,
      ((_tgt21 / "SKILL.md").exists(), _bak21, _is_link21, _res21))

# 23.2 --link 必须把 BUILD_DIST_WARNINGS 计入退出码并抑制 [OK]
_saved_bdw22 = list(wz2.BUILD_DIST_WARNINGS)
_saved_kap22 = wz2.KNOWN_AGENT_PATHS
_saved_bd22 = wz2.build_dist
_pa22 = TMP / "pa22"
(_pa22 / "auto-skills").mkdir(parents=True, exist_ok=True)


def _bd22():
    wz2.BUILD_DIST_WARNINGS.append("快照 .evolution 未能指回真源: boom")
    return TMP / "dist_pa22"


wz2.KNOWN_AGENT_PATHS = [("PA22", _pa22)]
wz2.build_dist = _bd22
wz2.BUILD_DIST_WARNINGS.clear()
def _la22(**k):
    # link_agents 内部会重建快照：让它在跑的时候失败（这才是 --link 的真实失败面）
    wz2.BUILD_DIST_WARNINGS.append("快照 .evolution 未能指回真源: boom")
    return {"linked": ["PA22"], "copied": [], "skipped": [], "errors": []}


_kw22 = {}


def _rows22(**k):
    _kw22.update(k)
    return [{"name": "PA22", "status": "linked", "path": str(_pa22 / "auto-skills")}]


_rc22, _out22 = _run_wz(["--link", "--mode", "link"], _rows22,
                        build_dist=_bd22, link_agents=_la22)
wz2.KNOWN_AGENT_PATHS = _saved_kap22
wz2.build_dist = _saved_bd22
wz2.BUILD_DIST_WARNINGS[:] = _saved_bdw22
check("--link：快照关键链接失败（BUILD_DIST_WARNINGS）必须 rc≠0、不打 [OK] 且传 suppress_ok",
      _rc22 != 0 and "[OK] 链接" not in _out22 and _kw22.get("suppress_ok") is True,
      (_rc22, _kw22, _out22[-180:]))

# 23.3 --deploy：link_agents 内部二次 build_dist 的失败不能被「先 captured 的空表」盖掉
_saved_bdw23 = list(wz2.BUILD_DIST_WARNINGS)
_saved_kap23 = wz2.KNOWN_AGENT_PATHS
_saved_bd23 = wz2.build_dist
_saved_la23 = wz2.link_agents
_pa23 = TMP / "pa23"
_pa23.mkdir(parents=True, exist_ok=True)
(_pa23 / "auto-skills").write_text("占位文件", encoding="utf-8")   # unlink 可成功，避免假绿
_calls23 = {"n": 0}


def _bd23():
    _calls23["n"] += 1
    if _calls23["n"] >= 2:          # 第二次（link_agents 内部重建）才失败
        wz2.BUILD_DIST_WARNINGS.append("快照 .evolution 未能指回真源: second")
    return TMP / "dist_pa23"


def _la23(**k):
    wz2.build_dist()                # 复现「link_agents 内部又重建一次快照」
    return {"linked": ["PA23"], "copied": [], "skipped": [], "errors": []}


_st23 = {"n": 0}


def _rows23(**_kw):
    _st23["n"] += 1
    st = "broken" if _st23["n"] == 1 else "ok"
    return [{"name": "PA23", "status": st, "path": str(_pa23 / "auto-skills")}]


wz2.KNOWN_AGENT_PATHS = [("PA23", _pa23)]
wz2.BUILD_DIST_WARNINGS.clear()
_rc23, _out23 = _run_wz(["--deploy"], _rows23, build_dist=_bd23, link_agents=_la23,
                        deploy_agents=lambda **k: {"connected": [], "purged": []})
wz2.KNOWN_AGENT_PATHS = _saved_kap23
wz2.build_dist = _saved_bd23
wz2.link_agents = _saved_la23
wz2.BUILD_DIST_WARNINGS[:] = _saved_bdw23
check("--deploy：二次 build_dist 的失败警告必须刷新进退出码（captured 空表不得盖掉它）",
      _rc23 != 0, (_rc23, _calls23, _out23[-160:]))

if os.name == "nt":
    # 23.4 祖先是指向**普通文件**的符号链接：也必须判 unsafe-root（否则 mkdir 报 WinError 183）
    _f24 = TMP / "plain24.txt"
    _f24.write_text("x", encoding="utf-8")
    _sym24 = TMP / "sym24"
    try:
        os.symlink(str(_f24), str(_sym24))     # 指向**普通文件**的符号链接
    except (OSError, NotImplementedError):
        _sym24 = None
    if _sym24 is not None:
        _saved_mem24 = os.environ.get("AUTO_SKILLS_MEMORY_DIR")
        os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(_sym24 / "vault" / "memory")
        try:
            _why24 = pr.unsafe_root_reason()
        finally:
            os.environ["AUTO_SKILLS_MEMORY_DIR"] = _saved_mem24
        check("init：祖先重解析点指向普通文件时必须判 unsafe-root（不是 mkdir-failed）",
              bool(_why24), _why24)

    # 23.5 dry-run 也必须过安全闸（以前会打印一份「在链接目标处建库」的计划并 rc=0）
    _anc25 = TMP / "anc25"
    _mklink("/J", _anc25, TMP / "ext25_missing")
    _saved_mem25 = os.environ.get("AUTO_SKILLS_MEMORY_DIR")
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(_anc25 / "vault" / "memory")
    try:
        _rd25 = pr.init(dry_run=True)
    finally:
        os.environ["AUTO_SKILLS_MEMORY_DIR"] = _saved_mem25
    check("init(dry_run=True)：祖先悬空 junction 时必须返回 unsafe-root（不得给出建库计划）",
          _rd25.get("reason") == "unsafe-root" and not _rd25.get("plan"),
          (_rd25.get("reason"), bool(_rd25.get("plan"))))

    # 23.6 status 遇到 .git junction：不得读出外部 remote，unsafe_root 必须非空
    _mem26 = TMP / "mem26" / "memory"
    _mem26.mkdir(parents=True, exist_ok=True)
    _extgit26 = TMP / "extgit26"
    _extgit26.mkdir(parents=True, exist_ok=True)
    _mklink("/J", TMP / "mem26" / ".git", _extgit26)
    _saved_mem26 = os.environ.get("AUTO_SKILLS_MEMORY_DIR")
    os.environ["AUTO_SKILLS_MEMORY_DIR"] = str(_mem26)
    _saved_gr26 = pr.get_remote
    _gr26 = []
    pr.get_remote = lambda: (_gr26.append(1), "")[1]     # 间谍：安全闸前不许解引用 .git
    try:
        _st26 = pr.status()
    finally:
        pr.get_remote = _saved_gr26
        os.environ["AUTO_SKILLS_MEMORY_DIR"] = _saved_mem26
    check("status：.git 是 junction 时 unsafe_root 非空，且**根本不调用** get_remote（不解引用 .git）",
          bool(_st26.get("unsafe_root")) and _gr26 == [],
          (_st26.get("unsafe_root"), len(_gr26)))

# 23.7 --check-deploy 必须发现「快照里多出真源已删的文件」与「快照 .evolution 不可达」
_src27 = TMP / "src27"
_src27.mkdir(parents=True, exist_ok=True)
(_src27 / "SKILL.md").write_text("# s", encoding="utf-8")
(_src27 / ".evolution").mkdir(parents=True, exist_ok=True)
_snap27 = TMP / "snap27"
_snap27.mkdir(parents=True, exist_ok=True)
(_snap27 / "SKILL.md").write_text("# s", encoding="utf-8")
(_snap27 / "obsolete_removed_from_src.py").write_text("old", encoding="utf-8")
_agent27 = TMP / "agent27"
_agent27.mkdir(parents=True, exist_ok=True)
_mklink("/J", _agent27 / "auto-skills", _snap27)
_saved_root27 = wz2.SKILL_ROOT
_saved_kap27 = wz2.KNOWN_AGENT_PATHS
wz2.SKILL_ROOT = _src27
wz2.KNOWN_AGENT_PATHS = [("PA27", _agent27)]
try:
    _rows27 = wz2.check_deployment(verbose=False)
finally:
    wz2.SKILL_ROOT = _saved_root27
    wz2.KNOWN_AGENT_PATHS = _saved_kap27
_r27 = _rows27[0]
check("--check-deploy：快照残留真源已删的文件、或快照 .evolution 不可达，都必须判 stale",
      _r27["status"] == "stale"
      and "obsolete_removed_from_src.py" in (_r27.get("extra") or [])
      and any(".evolution" in m for m in (_r27.get("missing") or [])),
      (_r27["status"], _r27.get("extra"), _r27.get("missing")))

# 23.8 connect_agents 遇到悬空链接：必须清掉并走复制，不许当作「已是链接形态」算成功
_root28 = TMP / "root28"
_root28.mkdir(parents=True, exist_ok=True)
_saved_kap28 = wz2.KNOWN_AGENT_PATHS
_saved_setval28 = wz2.config_manager.set_value
wz2.KNOWN_AGENT_PATHS = [("Fake28", _root28)]
wz2.config_manager.set_value = lambda *a, **k: None
try:
    _mklink("/J", _root28 / "auto-skills", TMP / "gone28")
    wz2.CONNECT_FAILURES.clear()
    _got28 = wz2.connect_agents()
    _fail28 = list(wz2.CONNECT_FAILURES)
finally:
    wz2.KNOWN_AGENT_PATHS = _saved_kap28
    wz2.config_manager.set_value = _saved_setval28
    wz2.CONNECT_FAILURES.clear()
check("connect_agents：悬空链接必须清掉后走真实复制（要么真复制成功，要么明确失败且不留链接）",
      (_got28 == ["Fake28"] and not _fail28
       and (_root28 / "auto-skills" / "SKILL.md").exists()
       and not wz2._is_junction(_root28 / "auto-skills"))
      or (_got28 == [] and _fail28 == ["Fake28"]
          and not wz2._is_junction(_root28 / "auto-skills")),
      (_got28, _fail28, wz2._is_junction(_root28 / "auto-skills")))

# 24) agy 第 74 轮：幂等链接要验指向 / 排除口径统一 / 混合态不打 [OK] / 全 missing 提示 / --link 顺序
# 24.1 既有 junction 指向**错误目录**（无 SKILL.md）时必须重建为正确的快照
_pa31 = TMP / "pa31"
(_pa31 / "auto-skills").parent.mkdir(parents=True, exist_ok=True)
_wrong31 = TMP / "wrong31"
_wrong31.mkdir(parents=True, exist_ok=True)
(_wrong31 / "other.txt").write_text("not a skill", encoding="utf-8")
_dist31 = TMP / "dist31"
_dist31.mkdir(parents=True, exist_ok=True)
(_dist31 / "SKILL.md").write_text("# ok", encoding="utf-8")
_mklink("/J", _pa31 / "auto-skills", _wrong31)
_saved_kap31 = wz2.KNOWN_AGENT_PATHS
_saved_bd31 = wz2.build_dist
_saved_sv31 = wz2.config_manager.set_value
wz2.KNOWN_AGENT_PATHS = [("PA31", _pa31)]
wz2.build_dist = lambda: _dist31
wz2.config_manager.set_value = lambda *a, **k: None
try:
    _res31 = wz2.link_agents(mode="link", agent_names=["PA31"])
finally:
    wz2.KNOWN_AGENT_PATHS = _saved_kap31
    wz2.build_dist = _saved_bd31
    wz2.config_manager.set_value = _saved_sv31
_tgt31 = _pa31 / "auto-skills"
check("--link 幂等：既有 junction 指向错目录时必须重建为快照（不许照记 linked）",
      _res31["linked"] == ["PA31"] and os.path.realpath(str(_tgt31)) == os.path.realpath(str(_dist31)),
      (_res31, os.path.realpath(str(_tgt31)), os.path.realpath(str(_dist31))))

# 24.2 既有链接指向**普通文件**时必须清掉并重建（旧实现直接记 linked）
_pa32 = TMP / "pa32"
_pa32.mkdir(parents=True, exist_ok=True)
_plain32 = TMP / "plain32.txt"
_plain32.write_text("x", encoding="utf-8")
try:
    os.symlink(str(_plain32), str(_pa32 / "auto-skills"))
    _sym32_ok = True
except (OSError, NotImplementedError):
    _sym32_ok = False
if _sym32_ok:
    _dist32 = TMP / "dist32"
    _dist32.mkdir(parents=True, exist_ok=True)
    (_dist32 / "SKILL.md").write_text("# ok", encoding="utf-8")
    _saved_kap32 = wz2.KNOWN_AGENT_PATHS
    _saved_bd32 = wz2.build_dist
    _saved_sv32 = wz2.config_manager.set_value
    wz2.KNOWN_AGENT_PATHS = [("PA32", _pa32)]
    wz2.build_dist = lambda: _dist32
    wz2.config_manager.set_value = lambda *a, **k: None
    try:
        _res32 = wz2.link_agents(mode="link", agent_names=["PA32"])
    finally:
        wz2.KNOWN_AGENT_PATHS = _saved_kap32
        wz2.build_dist = _saved_bd32
        wz2.config_manager.set_value = _saved_sv32
    check("--link 幂等：既有链接指向普通文件时必须清掉并重建（不许照记 linked）",
          _res32["linked"] == ["PA32"]
          and os.path.realpath(str(_pa32 / "auto-skills")) == os.path.realpath(str(_dist32)),
          (_res32, os.path.realpath(str(_pa32 / "auto-skills"))))

# 24.3 _file_map 与 build_dist 排除口径一致：源里的 *.bak / *.pyc 不得被判成「快照缺失」
_src33 = TMP / "src33"
_src33.mkdir(parents=True, exist_ok=True)
(_src33 / "SKILL.md").write_text("# s", encoding="utf-8")
(_src33 / "foo.bak").write_text("old", encoding="utf-8")
(_src33 / "bar.pyc").write_text("bin", encoding="utf-8")
(_src33 / "note.orig").write_text("x", encoding="utf-8")
# 链接必须指向**规范快照路径** SKILL_ROOT/.dist/snapshot：check_deployment 现在会
# 校验链接指向（指向别处即使内容一致也判 stale），把快照放 TMP 下会被正确地判陈旧。
_snap33 = _src33 / ".dist" / "snapshot"
_snap33.mkdir(parents=True, exist_ok=True)
(_snap33 / "SKILL.md").write_text("# s", encoding="utf-8")
_agent33 = TMP / "agent33"
_agent33.mkdir(parents=True, exist_ok=True)
_mklink("/J", _agent33 / "auto-skills", _snap33)
_saved_root33 = wz2.SKILL_ROOT
_saved_kap33 = wz2.KNOWN_AGENT_PATHS
wz2.SKILL_ROOT = _src33
wz2.KNOWN_AGENT_PATHS = [("PA33", _agent33)]
try:
    _rows33 = wz2.check_deployment(verbose=False)
finally:
    wz2.SKILL_ROOT = _saved_root33
    wz2.KNOWN_AGENT_PATHS = _saved_kap33
check("--check-deploy：源里的 *.bak/*.pyc/*.orig 不算分发内容（排除口径必须与 build_dist 一致）",
      _rows33[0]["status"] == "linked", (_rows33[0]["status"], _rows33[0].get("missing")))

# 24.4 --deploy 混合态（broken + ok）且二次 build 失败：不许先打「已重新分发 [OK]」
_saved_bdw34 = list(wz2.BUILD_DIST_WARNINGS)
_saved_kap34 = wz2.KNOWN_AGENT_PATHS
_saved_bd34 = wz2.build_dist
_saved_la34 = wz2.link_agents
_pa34ok = TMP / "pa34ok"
(_pa34ok / "auto-skills").mkdir(parents=True, exist_ok=True)
_pa34bad = TMP / "pa34bad"
(_pa34bad / "auto-skills").parent.mkdir(parents=True, exist_ok=True)
(_pa34bad / "auto-skills").write_text("占位文件", encoding="utf-8")
_calls34 = {"n": 0}


def _bd34():
    _calls34["n"] += 1
    if _calls34["n"] >= 2:
        wz2.BUILD_DIST_WARNINGS.append("快照 .evolution 未能指回真源: second")
    return TMP / "dist34"


def _la34(**k):
    wz2.build_dist()
    return {"linked": ["PA34B"], "copied": [], "skipped": [], "errors": []}


def _rows34(**_kw):
    return [{"name": "PA34OK", "status": "ok", "path": str(_pa34ok / "auto-skills")},
            {"name": "PA34B", "status": "broken", "path": str(_pa34bad / "auto-skills")}]


wz2.KNOWN_AGENT_PATHS = [("PA34OK", _pa34ok), ("PA34B", _pa34bad)]
wz2.BUILD_DIST_WARNINGS.clear()
_rc34, _out34 = _run_wz(["--deploy"], _rows34, build_dist=_bd34, link_agents=_la34,
                        deploy_agents=lambda **k: {"connected": [], "purged": []})
wz2.KNOWN_AGENT_PATHS = _saved_kap34
wz2.build_dist = _saved_bd34
wz2.link_agents = _saved_la34
wz2.BUILD_DIST_WARNINGS[:] = _saved_bdw34
check("--deploy 混合态：二次 build 失败时必须 rc≠0 且**不打**「已重新分发 [OK]」",
      _rc34 != 0 and "[OK] 已重新分发" not in _out34
      and "[OK] 全部根内容一致" not in _out34, (_rc34, _out34[-200:]))

# 24.5 --deploy 在「所有根都还没有 auto-skills」时提示不得说成「都是链接形态」
_rc35, _out35 = _run_wz(["--deploy"],
                        lambda **k: [{"name": "PA35", "status": "missing", "path": str(TMP / "none35")}],
                        build_dist=lambda: TMP / "dist35")
check("--deploy：全 missing 时提示必须是「还没有 auto-skills」，不得说成「都是链接形态」",
      "都是链接形态" not in _out35 and "还没有 auto-skills" in _out35, _out35[-160:])

# 24.6 --link 巡检发现 broken 时，输出不得同时出现「[OK] 链接」
_pa36 = TMP / "pa36"
(_pa36 / "auto-skills").mkdir(parents=True, exist_ok=True)
_rc36, _out36 = _run_wz(["--link", "--mode", "link"],
                        lambda **k: [{"name": "PA36", "status": "broken", "path": str(_pa36 / "auto-skills")}],
                        build_dist=lambda: TMP / "dist36",
                        link_agents=lambda **k: {"linked": ["PA36"], "copied": [], "skipped": [], "errors": []})
check("--link：巡检出 broken 时不得先打「[OK] 链接」（总结必须在巡检之后）",
      _rc36 != 0 and "[OK] 链接" not in _out36, (_rc36, _out36[-180:]))

# 24.7 connect_agents：既有链接指向普通文件时必须清掉并复制（不许算「已是链接形态」）
_root37 = TMP / "root37"
_root37.mkdir(parents=True, exist_ok=True)
_plain37 = TMP / "plain37.txt"
_plain37.write_text("x", encoding="utf-8")
try:
    os.symlink(str(_plain37), str(_root37 / "auto-skills"))
    _sym37_ok = True
except (OSError, NotImplementedError):
    _sym37_ok = False
if _sym37_ok:
    _saved_kap37 = wz2.KNOWN_AGENT_PATHS
    _saved_sv37 = wz2.config_manager.set_value
    wz2.KNOWN_AGENT_PATHS = [("Fake37", _root37)]
    wz2.config_manager.set_value = lambda *a, **k: None
    try:
        wz2.CONNECT_FAILURES.clear()
        _got37 = wz2.connect_agents()
        _fail37 = list(wz2.CONNECT_FAILURES)
    finally:
        wz2.KNOWN_AGENT_PATHS = _saved_kap37
        wz2.config_manager.set_value = _saved_sv37
        wz2.CONNECT_FAILURES.clear()
    _t37 = _root37 / "auto-skills"
    check("connect_agents：指向普通文件的链接必须清掉后复制（不许记成 connected 却没有内容）",
          (_got37 == ["Fake37"] and not _fail37 and (_t37 / "SKILL.md").exists()
           and not _t37.is_symlink())
          or (_got37 == [] and _fail37 == ["Fake37"] and not _t37.is_symlink()),
          (_got37, _fail37, _t37.is_symlink()))

# 25) agy 第 75 轮：copy 模式不得删链接 / --unlink 退出码 / 配置并集不抹别的根
# 25.1 --mode copy 绝不改动链接（错指链接也只能 skip，不许删）
_pa41 = TMP / "pa41"
_pa41.mkdir(parents=True, exist_ok=True)
_wrong41 = TMP / "wrong41"
_wrong41.mkdir(parents=True, exist_ok=True)          # 无 SKILL.md 的错指目标
_mklink("/J", _pa41 / "auto-skills", _wrong41)
_saved_kap41 = wz2.KNOWN_AGENT_PATHS
_saved_bd41 = wz2.build_dist
_saved_sv41 = wz2.config_manager.set_value
wz2.KNOWN_AGENT_PATHS = [("PA41", _pa41)]
wz2.build_dist = lambda: TMP / "dist41"
wz2.config_manager.set_value = lambda *a, **k: None
try:
    _res41 = wz2.link_agents(mode="copy", agent_names=["PA41"])
finally:
    wz2.KNOWN_AGENT_PATHS = _saved_kap41
    wz2.build_dist = _saved_bd41
    wz2.config_manager.set_value = _saved_sv41
check("--mode copy：绝不删链接（错指链接也只能 skip，链接必须还在）",
      _res41["skipped"] == ["PA41"] and not _res41["errors"]
      and wz2._is_junction(_pa41 / "auto-skills"),
      (_res41, wz2._is_junction(_pa41 / "auto-skills")))

# 25.2 --unlink CLI：失败必须 rc≠0 且不打 [OK]；成功则 rc=0
_rc42, _out42 = _run_wz(["--unlink"],
                        lambda **k: [{"name": "PA42", "status": "ok", "path": str(TMP / "pa42")}],
                        unlink_agents=lambda **k: {"copied": [], "skipped": [], "errors": ["PA42: boom"]})
check("--unlink：有错误时必须 rc≠0 且不打 [OK]", _rc42 != 0 and "[OK] 已改回独立副本" not in _out42,
      (_rc42, _out42[-160:]))
_rc43, _out43 = _run_wz(["--unlink"],
                        lambda **k: [{"name": "PA43", "status": "ok", "path": str(TMP / "pa43")}],
                        unlink_agents=lambda **k: {"copied": ["PA43"], "skipped": [], "errors": []},
                        purge_deployed_secrets=lambda **k: [])
check("--unlink：干净状态必须 rc=0 并打 [OK]", _rc43 == 0 and "[OK] 已改回独立副本" in _out43,
      (_rc43, _out43[-160:]))

# 25.3 配置并集：本次失败的目标根要被剔除，范围外的根必须保留
_root44 = TMP / "root44"
_root44.mkdir(parents=True, exist_ok=True)
_f44 = TMP / "f44.txt"
_f44.write_text("x", encoding="utf-8")
_mklink("/J", _root44 / "auto-skills", TMP / "gone44")     # 悬空链接 → 必然要重建
_saved_kap44 = wz2.KNOWN_AGENT_PATHS
_saved_set44 = wz2.config_manager.set_value
_saved_get44 = wz2.config_manager.get_value
_set44 = {}
_prev44 = ["KEEP_OUTSIDE", "Fake44"]
wz2.KNOWN_AGENT_PATHS = [("Fake44", _root44)]
wz2.config_manager.get_value = lambda k, *a, **kw: list(_prev44)
wz2.config_manager.set_value = lambda k, v, *a, **kw: _set44.update({"k": k, "v": v})
wz2.CONNECT_FAILURES.clear()
try:
    _got44 = wz2.connect_agents(agent_names=["Fake44"])
finally:
    wz2.KNOWN_AGENT_PATHS = _saved_kap44
    wz2.config_manager.get_value = _saved_get44
    wz2.config_manager.set_value = _saved_set44
    wz2.CONNECT_FAILURES.clear()
_v44 = _set44.get("v") or []
check("connect_agents：子集操作时本次失败根从配置剔除、范围外的根必须保留",
      ("Fake44" in _v44) == bool(_got44) and "KEEP_OUTSIDE" in _v44,
      (_got44, _v44))

# 25.4 --unlink：凭据巡检抛错也必须计入退出码（不许吞异常后打 [OK]）
def _purge_boom(**_kw):
    raise OSError("purge boom")


_rc45, _out45 = _run_wz(["--unlink"],
                        lambda **k: [{"name": "PA45", "status": "ok", "path": str(TMP / "pa45")}],
                        unlink_agents=lambda **k: {"copied": ["PA45"], "skipped": [], "errors": []},
                        purge_deployed_secrets=_purge_boom)
check("--unlink：凭据巡检失败必须 rc≠0 且不打 [OK]（不许吞异常）",
      _rc45 != 0 and "[OK] 已改回独立副本" not in _out45, (_rc45, _out45[-160:]))

failed = [r for r in RESULTS if not r[1]]
print()
print("=== %d/%d 通过 ===" % (len(RESULTS) - len(failed), len(RESULTS)))
if failed:
    for name, _ok, detail in failed:
        print("  FAIL: %s  %r" % (name, detail))
    print("TMP:", TMP)
    sys.exit(1)
print("ALL PASS")
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(0)






