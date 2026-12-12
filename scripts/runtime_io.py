"""普通追加式台账的公共 I/O。登记库和暂存队列另有互斥协议，不走这里。"""
from __future__ import annotations

import json
import os
import re
import socket
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable


def hostname() -> str:
    """主机名做文件名：只保留 [A-Za-z0-9_.-]，其余换 _，避免路径非法。"""
    try:
        raw = socket.gethostname() or "unknown-host"
    except Exception:
        raw = "unknown-host"
    return re.sub(r"[^A-Za-z0-9_.-]", "_", raw) or "unknown-host"


def event_header(event: str) -> dict[str, Any]:
    """操作日志与技能派发共享的四个有序字段。"""
    return {
        "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "host": hostname(),
        "pid": os.getpid(),
        "event": event,
    }


def append_jsonl(path: Path, entry: dict[str, Any]) -> bool:
    """先序列化再建目录；整行只 write 一次，不可写或不可序列化时返回 False。"""
    try:
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8", newline="\n") as stream:
            stream.write(line)
        return True
    except Exception:
        return False


def masked_display(value: str, *, empty: str, edge: int, separator: str) -> str:
    """仅供短字段展示。长度不超过八时全遮盖；长值两端最多各露四位。"""
    if not value:
        return empty
    if len(value) <= 8 or not 1 <= edge <= 4:
        return "***"
    return f"{value[:edge]}{separator}{value[-edge:]}"


def log_db_error(where: str, exc: BaseException, directory: Callable[[], Path] | None = None) -> None:
    """保留调用方的日志位置和格式。日志本身不可写时只向 stderr 报告异常类型。"""
    try:
        log_dir = directory() if directory else Path(__file__).resolve().parent.parent / ".evolution"
        log_dir.mkdir(parents=True, exist_ok=True)
        with open(log_dir / "db_sync_errors.log", "a", encoding="utf-8") as stream:
            stream.write(f"{datetime.now().isoformat(timespec='seconds')} [{where}] "
                         f"{type(exc).__name__}: {exc}\n")
    except Exception as error:
        try:
            print(f"[WARN] 无法写入落库错误日志（{type(error).__name__}）。", file=sys.stderr)
        except Exception:
            # 无可用的诊断通道时，不能让日志异常覆盖原始错误。
            return


def note_optional_failure(step: str, exc: BaseException | None = None) -> None:
    """可选能力的**真实失败**：只在 stderr 留一行，绝不抛、绝不动 stdout。

    与「正常跳过」（功能没启用 / 被隔离 / 撞锁）严格区分：跳过不调用这里。
    调用点必须是「已经确认这是异常」的位置，这样既不会把跳过当故障，
    也不会让异常在内层被 return False 吞掉之后彻底消失。
    """
    try:
        detail = f": {type(exc).__name__}" if exc is not None else ""
        sys.stderr.write(f"[可选能力失败] {step}{detail}\n")
        sys.stderr.flush()
    except Exception:
        return
