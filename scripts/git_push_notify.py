#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
git_push_notify.py — Git 一键提交推送并自动发送 Server酱 微信通知
===================================================================
功能说明：
1. 自动暂存并提交当前仓库全部更改 (git add -A && git commit -m)；
2. 自动推送至上游远端分支 (git push)；
3. 提取最新的 Commit Hash、变更文件统计与提交日志；
4. 自动通过 Server酱 Turbo API 将大型研发任务完成卡片推送到绑定的微信/手机端！

用法示例：
    # 提交并推送，自动发送微信通知
    python scripts/git_push_notify.py -m "feat: 完成核心功能重构与模块优化"

    # 指定项目名称与标签
    python scripts/git_push_notify.py -m "docs: 更新架构设计手册" --project "auto-skills" --tags "Git推送|文档更新"
"""

import os
import re
import sys
import argparse
import subprocess

if __package__:
    from .runtime_io import configure_cli_streams, print_text
    from . import private_sync_policy as _policy
    from .notify_push import notify_task_complete, resolve_sendkey as resolve_sendkey
else:
    _dir = os.path.dirname(os.path.abspath(__file__))
    if _dir not in sys.path and not any(
            os.path.normcase(os.path.abspath(p)) == os.path.normcase(_dir)
            for p in sys.path if isinstance(p, str)):
        sys.path.insert(0, _dir)
    from runtime_io import configure_cli_streams, print_text
    import private_sync_policy as _policy
    from notify_push import notify_task_complete, resolve_sendkey as resolve_sendkey

try:
    if __package__:
        from .sync_evolution import redact_for_notify as _redact_for_notify
    else:
        from sync_evolution import redact_for_notify as _redact_for_notify
except Exception:
    _redact_for_notify = None


def _outbound(text: str, limit: int = 800) -> str:
    """同一处处理标题、正文与附属字段。无法脱敏时使用固定占位。"""
    if _redact_for_notify is not None:
        try:
            value = _redact_for_notify(text, limit)
            if isinstance(value, str):
                return value
        except Exception:
            pass
    return "[内容未脱敏，已隐去]"


def run_cmd(cmd: list) -> tuple[int, str, str]:
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding="utf-8", errors="replace", timeout=90,
                             env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never"))
    except subprocess.TimeoutExpired:
        return 124, "", "Git 操作超时"
    except OSError:
        return 126, "", "Git 无法执行"
    return res.returncode, res.stdout.strip(), res.stderr.strip()


def git_commit_push_and_notify(commit_msg: str, project_name: str = "auto-skills",
                               tags: str = "Git推送|大型任务完成", sendkey: str = None):
    """通用项目推送。私有库须经 sync_evolution 独立审核。"""
    if _policy.outbound_issue():
        print_text("[ERROR] 当前安装仅限本机，未提交、推送或发送通知。请从源码核对部署。", file=sys.stderr)
        return False
    status, top, _ = run_cmd(["git", "rev-parse", "--show-toplevel"])
    if status or not top:
        print_text("[ERROR] 无法确认项目仓库", file=sys.stderr)
        return False
    if os.path.basename(os.path.normpath(top)).casefold() == ".evolution":
        print_text("[ERROR] 私有仓库请使用 sync_evolution.py --plan 核对范围后同步。", file=sys.stderr)
        return False
    branch_code, branch_str, _ = run_cmd(["git", "branch", "--show-current"])
    if branch_code or not branch_str or branch_str.startswith("-"):
        print_text("[ERROR] 当前没有可推送的本地分支", file=sys.stderr)
        return False
    safe_project = _outbound(project_name, 120)
    print_text(f"[*] 正在检查项目【{safe_project}】的提交状态...")
    code, status_out, _ = run_cmd(["git", "status", "-s"])
    if code:
        print_text("[ERROR] git status 失败，未提交或推送", file=sys.stderr)
        return False
    if status_out:
        if run_cmd(["git", "add", "-A"])[0]:
            print_text("[ERROR] git add 失败，未提交或推送", file=sys.stderr)
            return False
        if run_cmd(["git", "commit", "-m", commit_msg])[0]:
            print_text("[ERROR] git commit 失败，未推送", file=sys.stderr)
            return False
        print_text("[OK] 本地提交已完成")
    else:
        print_text("[*] 无需新提交，检查现有分支")
    code, hash_str, _ = run_cmd(["git", "rev-parse", "--short", "HEAD"])
    if code or not re.fullmatch("[0-9a-fA-F]{4,64}", hash_str):
        print_text("[ERROR] 无法确认本地提交，未推送", file=sys.stderr)
        return False
    _, diff_stat, _ = run_cmd(["git", "diff", "--shortstat", "HEAD~1", "HEAD"])
    if _policy.outbound_issue():
        print_text("[ERROR] 部署状态已变化，保留本地提交，未推送或发送通知。", file=sys.stderr)
        return False
    if run_cmd(["git", "push", "origin", branch_str])[0]:
        print_text("[ERROR] git push 失败，已保留本地提交", file=sys.stderr)
        return False
    print_text(f"[OK] Git 推送已完成（{hash_str}）")

    # 先处理整段，再取首行。跨行字段不能仅凭首行判定。
    summary = _outbound(commit_msg, 300).strip()
    safe_title = (summary.splitlines() or [""])[0][:120]
    counts = []
    for pattern, label in ((r"(\d+) files? changed", "%s 个文件"),
                           (r"(\d+) insertions?", "+%s"), (r"(\d+) deletions?", "−%s")):
        match = re.search(pattern, diff_stat)
        if match:
            counts.append(label % match.group(1))
    if counts:
        summary += "\n改动：" + " / ".join(counts)

    try:
        report = notify_task_complete(
            task_name=f"Git推送完成 - {safe_title}",
            project_name=safe_project,
            summary=summary,
            deliverables=[f"已推送至 {_outbound(branch_str, 120)} ({hash_str})"],
            git_commit=hash_str,
            sendkey=sendkey,
            tags=_outbound(tags, 120),
        )
        if report and report.get("failed_count"):
            print_text("[WARN] 部分通知未送达，Git 推送已完成", file=sys.stderr)
    except Exception as exc:
        print_text("[WARN] Git 已推送，通知未完成（%s）" % type(exc).__name__, file=sys.stderr)
    return True


def main():
    parser = argparse.ArgumentParser(description="Git 提交推送并自动发送 Server酱 微信通知")
    parser.add_argument("-m", "--message", required=True, help="Git 提交说明 (Commit Message)")
    parser.add_argument("-p", "--project", default="auto-skills", help="项目名称")
    parser.add_argument("--tags", default="Git推送|任务完成", help="Server酱分类标签")
    parser.add_argument("-k", "--sendkey", default=None, help="用指定的 Server酱 SendKey 更新本机通知配置")

    args = parser.parse_args()
    success = git_commit_push_and_notify(
        commit_msg=args.message,
        project_name=args.project,
        tags=args.tags,
        sendkey=args.sendkey
    )
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    configure_cli_streams()
    main()
