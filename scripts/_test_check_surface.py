#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""_test_check_surface.py — no-negative-echo 路径守卫的判据

修的是什么缺陷（不写下来，下一个人只会看到一堆断言）：
  `check_surface.py` 的 `_is_plain_directory()` 只判
  `st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT(0x400)`，于是 Windows 上
  任何「带重解析点但不是链接」的目录都被当成不安全路径。最典型的是 OneDrive
  云端占位（st_file_attributes=0x410，st_reparse_tag=0x9000001A）：
    · `_scan_root()` 直接抛 ScanInputError("scan_root_not_directory")，
      整个工具在 OneDrive 同步目录下拒跑；
    · 这与 wizard_setup / project_registry / tool_onboarder 里同一件事的三处
      实现口径相反（那三处早就改成「按标签判，只认 SYMLINK/MOUNT_POINT」）。
  正确口径：普通目录 = 是目录 且 不是链接；而「是链接」要按重解析标签判
  （0xA000000C SYMLINK / 0xA0000003 MOUNT_POINT），标签缺失时才退回属性位，
  并且退回时 fail-closed（不认识的重解析点仍按链接处理）。

判据分三段：
  A 单元判定（_is_plain_directory）：普通目录/普通文件/云端占位/三种链接标签/
    标签缺失 fail-closed —— 其中「云端占位」是本轮要修的，其余是防过度放宽。
  B 入口行为（_scan_root）：占位放行、链接仍拒 —— 方向不能反。
  C 祖先校验（_validate_relative_ancestors）：相对路径里穿 junction 仍拒。

隔离：只用临时目录 + FakeStat 伪造 Windows 属性；不读真实账本、不碰 .evolution。
"""
import sys
import os
import shutil
import stat
import tempfile
import importlib.util
from pathlib import Path

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append((name, detail))
    print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name, ("  -- " + detail) if detail else ""))


_CS_PATH = (
    Path(__file__).resolve().parent.parent
    / "tools"
    / "no-negative-echo"
    / "scripts"
    / "check_surface.py"
)
_spec = importlib.util.spec_from_file_location("check_surface_under_test", _CS_PATH)
cs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cs)

REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
TAG_CLOUD = 0x9000001A
TAG_SYMLINK = 0xA000000C
TAG_MOUNTPOINT = 0xA0000003


class FakeStat:
    """只承载 _is_plain_directory 会读到的字段。"""

    def __init__(self, mode, attributes=0, tag=None):
        self.st_mode = mode
        self.st_file_attributes = attributes
        if tag is not None:
            self.st_reparse_tag = tag
        self.st_size = 0
        self.st_dev = 0
        self.st_ino = 0


def _make_junction(link_path, target_path):
    """Windows 上造 junction 不需要提权（mklink /J）。"""
    import subprocess

    proc = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
        capture_output=True,
        text=True,
    )
    return proc.returncode == 0 and Path(link_path).exists()


def main():
    tmp = Path(tempfile.mkdtemp(prefix="cs_gate_"))
    real_dir = tmp / "real"
    real_dir.mkdir()
    (real_dir / "a.txt").write_text("hello", encoding="utf-8")
    plain_file = real_dir / "a.txt"

    print("\nA. 单元判定 _is_plain_directory")

    check(
        "A1 真目录判为普通目录",
        cs._is_plain_directory(os.lstat(real_dir)) is True,
        "mode=%o" % os.lstat(real_dir).st_mode,
    )
    check(
        "A2 真文件不判为普通目录",
        cs._is_plain_directory(os.lstat(plain_file)) is False,
    )
    check(
        "A3 OneDrive 云端占位(0x410/tag=0x9000001A)判为普通目录",
        cs._is_plain_directory(FakeStat(stat.S_IFDIR | 0o40755, REPARSE | 0x10, TAG_CLOUD))
        is True,
        "这是本轮修复目标：占位是真实目录，不是链接",
    )
    check(
        "A4 SYMLINK 标签(0xA000000C)不判为普通目录",
        cs._is_plain_directory(FakeStat(stat.S_IFDIR | 0o40755, REPARSE, TAG_SYMLINK)) is False,
    )
    check(
        "A5 MOUNT_POINT 标签(0xA0000003)不判为普通目录",
        cs._is_plain_directory(FakeStat(stat.S_IFDIR | 0o40755, REPARSE, TAG_MOUNTPOINT)) is False,
    )
    check(
        "A6 有重解析位但标签缺失时 fail-closed（按链接处理）",
        cs._is_plain_directory(FakeStat(stat.S_IFDIR | 0o40755, REPARSE, 0)) is False,
        "不认识的重解析点不能放行",
    )
    check(
        "A7 无属性无标签的目录仍判为普通目录",
        cs._is_plain_directory(FakeStat(stat.S_IFDIR | 0o40755, 0, 0)) is True,
    )

    print("\nB. 入口行为 _scan_root")

    _orig_lstat = cs._lstat_for_scan
    try:
        cs._lstat_for_scan = lambda p: FakeStat(stat.S_IFDIR | 0o40755, REPARSE | 0x10, TAG_CLOUD)
        try:
            resolved = cs._scan_root(real_dir)
            cloud_ok = os.path.abspath(resolved) == os.path.abspath(str(real_dir))
            cloud_err = ""
        except cs.ScanInputError as exc:
            cloud_ok = False
            cloud_err = exc.reason_code
        check(
            "B1 根目录是云端占位时放行（不再 scan_root_not_directory）",
            cloud_ok,
            cloud_err,
        )

        cs._lstat_for_scan = lambda p: FakeStat(stat.S_IFDIR | 0o40755, REPARSE, TAG_MOUNTPOINT)
        try:
            cs._scan_root(real_dir)
            link_rejected = False
            link_err = "未拒绝"
        except cs.ScanInputError as exc:
            link_rejected = exc.reason_code == "scan_root_not_directory"
            link_err = exc.reason_code
        check("B2 根目录是链接时仍拒绝（方向不能反）", link_rejected, link_err)

        cs._lstat_for_scan = lambda p: FakeStat(stat.S_IFDIR | 0o40755, REPARSE, 0)
        try:
            cs._scan_root(real_dir)
            unknown_rejected = False
            unknown_err = "未拒绝"
        except cs.ScanInputError as exc:
            unknown_rejected = exc.reason_code == "scan_root_not_directory"
            unknown_err = exc.reason_code
        check("B3 根目录是未知重解析点时仍拒绝（fail-closed）", unknown_rejected, unknown_err)
    finally:
        cs._lstat_for_scan = _orig_lstat

    print("\nC. 祖先校验 _validate_relative_ancestors")

    junction_ok = False
    if os.name == "nt":
        link_dir = tmp / "linked"
        real_target = tmp / "target"
        real_target.mkdir()
        junction_ok = _make_junction(link_dir, real_target)
    else:
        link_dir = tmp / "linked"
        try:
            os.symlink(str(tmp / "target"), str(link_dir))
            junction_ok = True
        except OSError:
            junction_ok = False

    if junction_ok:
        try:
            cs._validate_relative_ancestors(tmp, "linked/a.txt")
            anc_rejected = False
            anc_err = "未拒绝"
        except cs.ScanInputError as exc:
            anc_rejected = exc.reason_code == "unsafe_path_component"
            anc_err = exc.reason_code
        check("C1 相对路径穿过 junction 时仍判 unsafe_path_component", anc_rejected, anc_err)

        try:
            cs._validate_relative_ancestors(tmp, "real/a.txt")
            anc_ok = True
            anc_err2 = ""
        except cs.ScanInputError as exc:
            anc_ok = False
            anc_err2 = exc.reason_code
        check("C2 相对路径走真实子目录时放行", anc_ok, anc_err2)
    else:
        check("C1 相对路径穿过 junction 时仍判 unsafe_path_component", False, "无法创建 junction")
        check("C2 相对路径走真实子目录时放行", False, "无法创建 junction")

    shutil.rmtree(tmp, ignore_errors=True)

    print("\n%d/%d PASS" % (len(PASS), len(PASS) + len(FAIL)))
    if FAIL:
        print("\nFAILED:")
        for n, d in FAIL:
            print("  - %s%s" % (n, ("  -- " + d) if d else ""))
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
