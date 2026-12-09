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
from datetime import datetime

try:
    from notify_push import notify_task_complete, resolve_sendkey
except ImportError:
    # 兼容脚本所在目录
    sys.path.insert(0, os.path.dirname(__file__))
    from notify_push import notify_task_complete, resolve_sendkey

try:  # 外发脱敏：提交说明会进第三方推送服务，必须先走与通知同一条脱敏链路
    from sync_evolution import redact_for_notify as _redact_for_notify
except Exception:  # noqa: BLE001 — 拿不到脱敏就不外发正文，见 _outbound()
    _redact_for_notify = None


def _outbound(text: str, limit: int = 800) -> str:
    """外发前的唯一收口：脱敏拿不到就不带正文（宁缺不漏）。"""
    if _redact_for_notify is None:
        print("[WARN] 脱敏模块不可用，通知正文已隐去，避免明文外发。")
        return "[提交说明未脱敏，已隐去]"
    return _redact_for_notify(text, limit)


def run_cmd(cmd: list) -> tuple[int, str, str]:
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    return res.returncode, res.stdout.strip(), res.stderr.strip()


def git_commit_push_and_notify(commit_msg: str, project_name: str = "auto-skills", tags: str = "Git推送|大型任务完成", sendkey: str = None):
    print(f"[*] 正在为项目【{project_name}】执行 Git 暂存与提交...")

    # 1. 检查是否有变动
    code, status_out, _ = run_cmd(["git", "status", "-s"])
    if not status_out:
        print("[!] 当前工作区无任何未提交更改，无需再次提交。")
        # 仍可推送已有提交
    else:
        # 2. git add -A
        run_cmd(["git", "add", "-A"])
        # 3. git commit
        c_code, c_out, c_err = run_cmd(["git", "commit", "-m", commit_msg])
        if c_code != 0 and "nothing to commit" not in c_out and "nothing to commit" not in c_err:
            print(f"[ERROR] git commit 失败: {c_err}")
            return False
        print(f"[OK] git commit 成功: {commit_msg}")

    # 4. 获取最新提交哈希与日志
    _, hash_str, _ = run_cmd(["git", "rev-parse", "--short", "HEAD"])
    _, branch_str, _ = run_cmd(["git", "branch", "--show-current"])
    _, diff_stat, _ = run_cmd(["git", "diff", "--stat", "HEAD~1", "HEAD"])

    # 5. git push
    print(f"[*] 正在推送到远端仓库 (branch: {branch_str})...")
    p_code, p_out, p_err = run_cmd(["git", "push", "origin", branch_str])
    if p_code != 0:
        print(f"[ERROR] git push 失败: {p_err or p_out}")
        return False
    print(f"[OK] git push 推送成功！(Commit: {hash_str})")

    # 6. 发送 Server酱 微信通知
    # ── 人看 / AI 看分层（2026-10-02）──
    # 原先这里把 `git diff --stat` 原文（截 400 字符）装进 ```text 代码块塞给手机 ——
    # 手机上那是一坨等宽表格，读不了。**完整 diff 留在 commit message 里**
    # （AI 与桌面端看），通知只给一行数字概要。
    stat_line = ""
    if diff_stat:
        parts = []
        _m = re.search(r"(\d+) files? changed", diff_stat)
        if _m:
            parts.append("%s 个文件" % _m.group(1))
        _m = re.search(r"(\d+) insertions?", diff_stat)
        if _m:
            parts.append("+%s" % _m.group(1))
        _m = re.search(r"(\d+) deletions?", diff_stat)
        if _m:
            parts.append("−%s" % _m.group(1))
        if parts:
            stat_line = "改动：" + " / ".join(parts)

    # 提交说明是**自由文本**，会经微信通知外发。按外发契约（codex 第 14 轮裁决）
    # 不猜边界：交给 redact_for_notify 判定，不可判就整条隐去，绝不部分遮蔽。
    try:
        from sync_evolution import redact_for_notify as _rf
        _safe_commit = _rf(commit_msg, 300)
    except Exception:
        _safe_commit = "[提交说明含不确定内容，已隐去]"
    summary = _safe_commit.strip()
    if stat_line:
        summary += "\n" + stat_line
    _title_line = (commit_msg.strip().splitlines() or [""])[0]
    safe_title = _outbound(_title_line, 120)
    # 交付物不再自动塞「100% 通过」这类**未经当次验证**的话术
    deliverables = [f"已推送至 {branch_str} ({hash_str})"]

    print("[*] 正在发送 Server酱 微信通知...")
    notify_task_complete(
        # 标题只取首行（main 的 #6 口径）：多行说明进标题会把整段塞进推送横幅。
        task_name=f"Git推送完成 - {_safe_commit.strip().splitlines()[0] if _safe_commit.strip() else ''}",
        project_name=project_name,
        summary=summary,
        deliverables=deliverables,
        git_commit=hash_str,
        sendkey=sendkey,
        tags=tags
    )
    return True


def main():
    parser = argparse.ArgumentParser(description="Git 提交推送并自动发送 Server酱 微信通知")
    parser.add_argument("-m", "--message", required=True, help="Git 提交说明 (Commit Message)")
    parser.add_argument("-p", "--project", default="auto-skills", help="项目名称")
    parser.add_argument("--tags", default="Git推送|任务完成", help="Server酱分类标签")
    parser.add_argument("-k", "--sendkey", default=None, help="自定义 Server酱 SendKey")

    args = parser.parse_args()
    success = git_commit_push_and_notify(
        commit_msg=args.message,
        project_name=args.project,
        tags=args.tags,
        sendkey=args.sendkey
    )
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
