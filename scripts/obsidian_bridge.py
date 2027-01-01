#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
obsidian_bridge.py — Obsidian 知识库双向互通、在线端点接入与自适应同步桥梁 (v2.0)
==================================================================================
核心特性：
1. 【本地与在线双模知识库支持 (Local & Online Vaults)】：
   - 本地知识库：支持本地文件夹 (如 D:\\YourVault, ~/Documents/Obsidian Vault)；
   - 在线知识库：支持填入在线知识库 URL (如 https://your-wiki.example.com, REST API, WebDAV, SilverBullet)；
   - 访问密钥：支持填入访问密钥 / Bearer Token 进行安全鉴权；
   - 极其包容：在线地址与访问密钥【均可完全留空】！留空时不报错，自适应回退到纯本地知识库模式。
2. 【首次自动侦测与同步方式决策 (Auto-Detection)】：
   - 首次运行或未指定参数时，系统自动扫描并识别：
     * 探测本地是否存在已有 Obsidian 仓库；
     * 探测该目录是否包含 Git 版本控制 (Git-backed Vault)；
     * 探测环境变量或配置中是否有在线知识库端点；
     * 自主确定最优同步机制：
       - `hybrid` (本地 + 在线双向镜像)
       - `git_sync` (本地 Git 仓库联动提交同步)
       - `online_api` (纯在线知识库 REST/Markdown 接口同步)
       - `local_folder` (标准本地 Markdown 双向热同步)
       - `standalone_vault` (若皆为空，自动在 .evolution/ 内就地建立独立自洽知识库)
3. 【双向技能与经验流动】：
   - `import`: 扫描知识库中带有 `#skill` 标签的笔记，自动沉淀为私有技能 (.evolution/custom_skills/)；
   - `export`: 将已沉淀的研发技能或任务复盘日志，按双链格式同步回 Obsidian 知识库；
   - `sync`: 增量比对与双向知识对齐。
"""

import os
import re
import sys
import json
import argparse
import tempfile
import subprocess
import urllib.request
import urllib.parse
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Any, Optional, Tuple

if __package__:  # 作为包内模块运行（python -m scripts.<本文件>）时走相对导入
    from .runtime_io import checked_jsonl_opener, configure_cli_streams, file_lock, masked_display
    from . import private_sync_policy as _policy
else:  # 直接运行脚本 / 按文件路径加载：先把 scripts/ 放进 sys.path，再按顶层导入
    import os as _os
    import sys as _sys
    _here = _os.path.dirname(_os.path.abspath(__file__))
    if _here not in _sys.path and not any(
            _os.path.normcase(_os.path.abspath(p)) == _os.path.normcase(_here)
            for p in _sys.path if isinstance(p, str)):
        _sys.path.insert(0, _here)
    from runtime_io import checked_jsonl_opener, configure_cli_streams, file_lock, masked_display
    import private_sync_policy as _policy

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
EVOLUTION_DIR = SKILL_ROOT / ".evolution"
CFG_PATH = EVOLUTION_DIR / "obsidian_sync" / "config.json"
CUSTOM_SKILLS_DIR = EVOLUTION_DIR / "custom_skills"
JOURNAL_DIR = EVOLUTION_DIR / "journal"

DEFAULT_CANDIDATE_PATHS = [
    Path.home() / "ObsidianVault",   # 通用家目录变体，不绑盘符
    Path.home() / "Documents" / "Obsidian Vault",
    Path.home() / "Obsidian",
    Path.home() / "Documents" / "ObsidianVault"
]


def mask_token(token: str) -> str:
    """脱敏显示，保留当前渠道的空值提示和截断格式。"""
    return masked_display(token, empty="<未配置 / 留空>", edge=3, separator="***")


def auto_detect_obsidian_env(
    explicit_vault: Optional[str] = None,
    explicit_online_url: Optional[str] = None,
    explicit_token: Optional[str] = None
) -> Dict[str, Any]:
    """
    首次自动确定知识库的信息和同步方式
    """
    _validate_location()
    print("[*] 正在自动侦测 Obsidian 知识库环境与最优同步机制...")

    # 1. 确定本地路径
    local_vault_path = ""
    if explicit_vault is not None:
        # 显式传参（哪怕是空白串）就**不再自动探测**：'   '.strip() 为空时若回退，
        # 会拿内置库把用户原来的有效配置覆盖掉。
        if not explicit_vault.strip():
            raise ValueError("显式指定的 Obsidian 知识库路径为空；要让程序自动探测请勿传 --obsidian")
        p = Path(explicit_vault.strip())
        if not p.is_dir():
            # 显式点名一个不存在的路径时**绝不能**悄悄回退到内置库：调用方会以为
            # 自己配的是那个目录，实际写进默认 vault，全程只看到「成功」。
            raise ValueError("显式指定的 Obsidian 知识库路径不存在: %s" % p)
        local_vault_path = str(p.resolve())
    else:
        for candidate in DEFAULT_CANDIDATE_PATHS:
            if candidate.exists() and candidate.is_dir():
                local_vault_path = str(candidate.resolve())
                break

    # 2. 确定在线地址与密钥 (支持传参或环境变量，可留空)
    online_url = (os.environ.get("OBSIDIAN_ONLINE_URL", "")
                  if explicit_online_url is None else explicit_online_url).strip()
    access_token = (os.environ.get("OBSIDIAN_ACCESS_TOKEN", "")
                    if explicit_token is None else explicit_token).strip()

    # 3. 判定本地是否为 Git 仓库
    is_git_vault = False
    git_remote = ""
    if local_vault_path:
        git_dir = Path(local_vault_path) / ".git"
        if git_dir.exists():
            is_git_vault = True
            try:
                res = subprocess.run(
                    ["git", "config", "--get", "remote.origin.url"],
                    cwd=local_vault_path,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace", timeout=10
                )
                git_remote = res.stdout.strip()
            except Exception:
                pass

    if not local_vault_path and not online_url:
        fallback_dir = EVOLUTION_DIR / "obsidian_sync" / "default_vault"
        fallback_dir.mkdir(parents=True, exist_ok=True)
        local_vault_path = str(fallback_dir.resolve())
    detected_cfg = {
        "version": "2.0",
        "enabled": True,
        "vault_path": local_vault_path,
        "online_url": online_url,
        "access_token": access_token,
        "is_git_backed": is_git_vault,
        "git_remote": git_remote,
        "sync_folders": ["skills", "workflows", "knowledge", "prompts"],
        "tag_filter": ["#skill", "#workflow", "#prompt", "#agent-skill"],
        "detected_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }

    _update_mode(detected_cfg)
    print(f"  [+] 自动判定同步方式: 【{detected_cfg['sync_mode']}】")
    return detected_cfg


def _update_mode(cfg):
    local, online = cfg.get("vault_path"), cfg.get("online_url")
    if online:
        kind = "hybrid" if local else "online_api"
    elif local and cfg.get("is_git_backed"):
        kind = "git_sync"
    elif local and Path(local) == EVOLUTION_DIR / "obsidian_sync" / "default_vault":
        kind = "standalone_vault"
    else:
        kind = "local_folder" if local else "unconfigured"
    cfg["sync_mode"] = kind
    # 不把端点或远端 URL 再拼进描述字段，旧配置也不应在查看状态时回显。
    cfg["mode_description"] = {
        "hybrid": "本地目录与在线端点", "online_api": "在线知识库",
        "git_sync": "本地 Git 知识库", "local_folder": "本地文件夹",
        "standalone_vault": "内置知识库", "unconfigured": "尚未配置目标",
    }[kind]


def _validate_location():
    try:
        _policy.validate_evolution_root(EVOLUTION_DIR)
        if _policy._root_link(CFG_PATH.parent):
            raise ValueError("本机 Obsidian 配置目录不可通过链接指向其他位置")
    except _policy.PolicyError as exc:
        raise ValueError("私有目录不可用（%s）" % exc) from None


def _validate_config_fields(cfg):
    if not isinstance(cfg, dict) or any(
            cfg.get(k) is not None and not isinstance(cfg[k], str)
            for k in ("vault_path", "access_token", "online_url")):
        raise ValueError("Obsidian 配置字段无效")
    if "sync_folders" in cfg and (not isinstance(cfg["sync_folders"], list)
                                  or not all(isinstance(v, str) for v in cfg["sync_folders"])):
        raise ValueError("Obsidian 文件夹清单无效")


def _read_existing_config():
    _validate_location()
    try:
        with open(CFG_PATH, "rb", opener=checked_jsonl_opener) as stream:
            cfg = _policy._parse_row(stream.read())
        _validate_config_fields(cfg)
        return cfg
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        raise ValueError("Obsidian 配置无法读取，请核对原文件。") from None


def configure_vault(vault=None, online=None, token=None):
    """仅在首次初始化时填充默认选项。以后只更新用户明确指定的字段。"""
    _validate_location()
    if vault is None and online is None and token is None:
        existing = _read_existing_config()
        if existing is not None:
            return existing
    with file_lock(CFG_PATH):
        existing = _read_existing_config()
        if existing is None:
            cfg = auto_detect_obsidian_env(vault, online, token)
        else:
            cfg = existing.copy()
            if online is not None:
                cfg["online_url"] = online.strip()
            if token is not None:
                cfg["access_token"] = token.strip()
            if vault is not None:
                update = auto_detect_obsidian_env(vault, cfg.get("online_url") or "",
                                                  cfg.get("access_token") or "")
                for k in ("vault_path", "is_git_backed", "git_remote", "detected_at"):
                    cfg[k] = update[k]
            if cfg == existing:
                return cfg
            _update_mode(cfg)
        if not save_config(cfg):
            raise OSError("保存 Obsidian 配置失败")
        return cfg


def load_config() -> Dict[str, Any]:
    """首次自动探测；原配置读取失败时绝不重置。"""
    return configure_vault()


def save_config(cfg: Dict[str, Any]) -> bool:
    tmp = None
    try:
        _validate_config_fields(cfg)
        _validate_location()
        with file_lock(CFG_PATH):
            # 即使从库接口直接保存，也不覆盖无法解析或有歧义的旧配置。
            _read_existing_config()
            cfg = dict(cfg, updated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".tmp",
                                             dir=CFG_PATH.parent, delete=False) as f:
                tmp = Path(f.name)
                json.dump(cfg, f, ensure_ascii=False, indent=2, allow_nan=False)
            os.replace(tmp, CFG_PATH)
        return True
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        print(f"[ERROR] 保存 Obsidian 配置失败（{type(exc).__name__}）", file=sys.stderr)
        return False
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


# ==============================================================================
# 在线知识库 HTTP 适配器 (支持 Bearer Token 鉴权)
# ==============================================================================

def push_note_to_online_vault(online_url: str, token: str, subfolder: str, filename: str, content: str) -> Tuple[bool, str]:
    """
    向在线知识库推送 Markdown 笔记
    """
    if not online_url:
        return False, "在线知识库地址为空"
    if _policy.outbound_issue():
        return False, "当前安装仅限本机，未推送笔记"

    base_url = online_url.rstrip("/")
    api_url = f"{base_url}/api/v1/notes/{subfolder}/{filename}"

    headers = {
        "Content-Type": "text/markdown; charset=utf-8",
        "User-Agent": "AutoSkills-ObsidianBridge/2.0"
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        req = urllib.request.Request(
            api_url,
            data=content.encode("utf-8"),
            headers=headers,
            method="PUT"
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return True, f"在线同步成功 (HTTP {resp.status})"
    except Exception as e:
        # 如果特定 PUT 接口不可用，记录但不阻断主流程
        return False, f"在线推送失败（{type(e).__name__}）"


# ==============================================================================
# 本地与在线导入 / 导出核心动作
# ==============================================================================

def import_skills_from_obsidian(vault_path: Optional[str] = None) -> Tuple[List[str], List[str]]:
    """
    从 Obsidian 知识库中检索 #skill 笔记并导入为私有 custom_skills

    返回 (imported, errors)。errors 为空才算全部成功：
    「知识库里没有带 #skill 的笔记」与「有笔记但全部解析失败」对使用者的
    意义完全不同，调用方必须能从返回值上分辨这两件事，并据此决定退出码。
    """
    try:
        _validate_location()
        if _policy._root_link(CUSTOM_SKILLS_DIR):
            raise ValueError("无效的技能目录")
        cfg = load_config() if vault_path is None else {}
    except (OSError, ValueError) as exc:
        return [], ["无法读取 Obsidian 配置（%s）" % type(exc).__name__]
    # 必须先在**字符串**上判空：Path("") 等于当前工作目录，既 exists() 为真、也会被
    # rglob 递归扫描——于是「路径没配」被当成「扫当前目录」，一次都不报错。
    raw_vault = (vault_path if vault_path is not None else cfg.get("vault_path", "")) or ""
    raw_vault = str(raw_vault).strip()
    if not raw_vault:
        msg = "未配置 Obsidian 本地知识库路径（vault_path 为空），无法导入"
        print(f"[ERROR] {msg}")
        return [], [msg]
    target_vault = Path(raw_vault)
    if not target_vault.is_dir():
        msg = f"Obsidian 本地知识库路径不存在: {target_vault}"
        print(f"[ERROR] {msg}")
        return [], [msg]

    CUSTOM_SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    imported = []

    print(f"[*] 正在从知识库【{target_vault}】扫描具备 #skill 标记的笔记...")
    failed: List[str] = []
    seen: Dict[str, str] = {}          # 归一化技能名 → 首个来源笔记，用于暴露撞名
    collisions: List[str] = []
    for md_file in target_vault.rglob("*.md"):
        # 只解释知识库内部的目录。库上方的隐藏目录或 skills 目录均与笔记无关。
        rel_path = md_file.relative_to(target_vault)
        if any(part.startswith(".") for part in rel_path.parts):
            continue

        try:
            text = md_file.read_text(encoding="utf-8", errors="ignore")
            folded = text.lower()
            is_skill_candidate = (
                "#skill" in folded or "#agent-skill" in folded or
                any(part.casefold() == "skills" for part in rel_path.parent.parts)
            )

            if is_skill_candidate:
                skill_name = re.sub(r"[^\w\-_]", "-", md_file.stem.lower()).strip("-")
                if not skill_name:
                    continue

                # 撞名检测：归一化会把 "My Skill" 与 "My-Skill" 都变成 my-skill，
                # 后写的会静默覆盖先写的，而两条都报「导入成功」——
                # 使用者以为两个技能都进来了。必须点名说清楚。
                if skill_name in seen:
                    collisions.append(
                        "%s ← '%s' 与 '%s'（后者覆盖前者）"
                        % (skill_name, seen[skill_name], md_file.name))
                else:
                    seen[skill_name] = md_file.name

                dest_dir = CUSTOM_SKILLS_DIR / skill_name
                dest_dir.mkdir(parents=True, exist_ok=True)
                dest_skill_md = dest_dir / "SKILL.md"
                existed = dest_skill_md.exists()

                first_line = f"Obsidian 导入技能: {md_file.stem}"
                lines = [l.strip() for l in text.splitlines() if l.strip() and not l.strip().startswith(("#", "---", "tags:"))]
                if lines:
                    first_line = lines[0][:100]

                clean_text = re.sub(r"^---\s*\n.*?\n---", "", text, flags=re.DOTALL).strip()
                # description / vault_rel_path 一律用 json.dumps 生成 ——
                # 它产出的是合法 YAML 双引号标量，会自动转义正文里的引号与反斜杠。
                # 直接 f'"{值}"' 会把「他说"你好"」这类首行写成非法 YAML，
                # 后果是该技能的 frontmatter 整块解析不了。
                desc_yaml = json.dumps(first_line, ensure_ascii=False)
                rel_yaml = json.dumps(str(rel_path), ensure_ascii=False)
                formatted_content = f"""---
name: {skill_name}
description: {desc_yaml}
metadata:
  source: "obsidian-vault"
  vault_rel_path: {rel_yaml}
---

{clean_text}
"""
                dest_skill_md.write_text(formatted_content, encoding="utf-8")
                imported.append(skill_name)
                print(f"  [{'~' if existed else '+'}] "
                      f"{'更新' if existed else '导入'}私有 Skill 成功: "
                      f"{skill_name} (来自 {md_file.name})")
        except Exception as e:
            # 逐条失败必须记账：否则「0 个」会被读成「知识库里本来就没有」，
            # 而真实原因可能是全部解析失败（本函数就曾因漏 import re 而
            # 每个文件都抛 NameError，却仍然打印「导入完成」）。
            failed.append("%s: %s: %s" % (md_file.name, type(e).__name__, e))
            print(f"  [!] 解析笔记 {md_file.name} 失败: {e}")

    # 汇总：把「没有可导入的」与「全都失败了」区分开，这两件事对使用者
    # 的意义完全不同，不能共用同一句话。
    if failed:
        print(f"[!] 有 {len(failed)} 个笔记解析失败（未导入）：", file=sys.stderr)
        for item in failed[:5]:
            print(f"      {item}", file=sys.stderr)
        if len(failed) > 5:
            print(f"      …另有 {len(failed) - 5} 个", file=sys.stderr)
    if collisions:
        print(f"[!] 有 {len(collisions)} 组技能名撞名（归一化后同名，后者已覆盖前者）：",
              file=sys.stderr)
        for item in collisions:
            print(f"      {item}", file=sys.stderr)
        print("      若要两个都保留，请把笔记文件名改成归一化后不相同的名字。",
              file=sys.stderr)

    if imported:
        # 报「唯一技能数」而不是「导入动作次数」：撞名时同一次运行会出现重复名字，
        # 按 len(imported) 报会说出「4 个技能」而磁盘上只有 3 个 —— 数字失实
        # 比不报更糟，使用者会拿它去对账。
        uniq = len(set(imported))
        extra = (f"（另有 {len(imported) - uniq} 次为同名覆盖，见上）"
                 if len(imported) > uniq else "")
        print(f"[OK] 导入完成！知识库中现有 {uniq} 个私有技能（{CUSTOM_SKILLS_DIR}）{extra}")
    elif failed:
        print(f"[FAIL] 未导入任何技能：{len(failed)} 个候选笔记全部解析失败"
              f"（原因见上）", file=sys.stderr)
    else:
        print("[OK] 知识库中未发现带 #skill / #agent-skill 标记的笔记，无需导入。")

    # 操作日志：知识库导入是「技能下载」的第二条来源（第一条是 tool_onboarder 收拢外部目录）。
    # 记 skips/failed 的数量，而不是只记成功 —— 「导入 0 个」到底是知识库里没有，
    # 还是全部解析失败，事后必须能从日志里分清。
    try:
        if __package__:
            from .op_journal import record as _journal_record
        else:
            from op_journal import record as _journal_record
        _journal_record(
            "skill.download",
            skill=(",".join(sorted(set(imported))) or None),
            source="obsidian-vault",
            vault=str(target_vault),
            imported=len(set(imported)),
            failed=len(failed),
            collisions=len(collisions),
        )
    except Exception:
        pass
    return imported, failed


def export_skill_to_obsidian(
    skill_name: str,
    target_subfolder: str = "skills",
    vault_path: Optional[str] = None
) -> bool:
    """
    将指定的本地技能导出为 Obsidian 知识库笔记 (同时支持本地落盘与在线推送)
    """
    cfg = load_config()
    # 同上：空串不能交给 Path() 兜底成当前目录，否则导出会把笔记写进 cwd/skills。
    raw_vault = (vault_path if vault_path is not None else cfg.get("vault_path", "")) or ""
    raw_vault = str(raw_vault).strip()
    target_vault = Path(raw_vault) if raw_vault else None
    online_url = cfg.get("online_url", "")
    token = cfg.get("access_token", "")

    # 查找技能
    skill_file = None
    for d in [SKILL_ROOT / "tools" / skill_name, CUSTOM_SKILLS_DIR / skill_name]:
        sf = d / "SKILL.md"
        if sf.exists():
            skill_file = sf
            break

    if not skill_file:
        print(f"[ERROR] 未找到技能【{skill_name}】的 SKILL.md")
        return False

    content = skill_file.read_text(encoding="utf-8")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    obsidian_note = f"""---
title: "{skill_name}"
tags:
  - skill
  - auto-skills
  - agent-harness
exported_at: "{now_str}"
---

# 🤖 Agent Skill: {skill_name}

> 本文由 `auto-skills` 知识库桥接器于 {now_str} 自动导出沉淀。

{content}
"""

    # 1. 本地落盘
    # 口径：返回值只代表「该写的都写成功了」。配了路径却写不出去、
    # 配了在线端点却推不上去，都不能靠「另一个目标看起来可用」糊过去——
    # 旧实现 return local_ok or bool(online_url) 在本地未绑定、在线推送失败时
    # 依然返回 True，使用者拿到的是一条「导出成功」的假信号。
    wrote: List[str] = []
    errors: List[str] = []
    if target_vault is not None and target_vault.is_dir():
        try:
            out_dir = target_vault / target_subfolder
            out_dir.mkdir(parents=True, exist_ok=True)
            out_file = out_dir / f"{skill_name}.md"
            out_file.write_text(obsidian_note, encoding="utf-8")
        except Exception as e:
            errors.append(f"写入本地知识库失败: {type(e).__name__}: {e}")
        else:
            print(f"[OK] 技能【{skill_name}】已保存至本地 Obsidian 笔记: {out_file}")
            wrote.append("本地")
    elif raw_vault:
        # 指定了路径（显式参数或配置）但目录不存在：静默跳过会让使用者以为已经导出过
        errors.append(f"指定的本地知识库路径不存在: {raw_vault}")

    # 2. 若配置了在线知识库，尝试在线推送
    if online_url:
        print("[*] 正在推送到已配置的在线知识库...")
        ok, msg = push_note_to_online_vault(
            online_url=online_url,
            token=token,
            subfolder=target_subfolder,
            filename=f"{skill_name}.md",
            content=obsidian_note
        )
        if ok:
            print(f"  [+] 在线同步成功: {msg}")
            wrote.append("在线")
        else:
            print(f"  [!] 在线同步失败: {msg}", file=sys.stderr)
            errors.append(f"在线推送失败: {msg}")

    for item in errors:
        print(f"[FAIL] {item}", file=sys.stderr)
    if errors:
        return False
    if not wrote:
        print("[FAIL] 未绑定本地知识库路径，也未配置在线端点，没有任何可写目标。",
              file=sys.stderr)
        return False
    return True


def print_bridge_status():
    cfg = _read_existing_config() or {}
    _update_mode(cfg)
    print("\n" + "=" * 70)
    print("📚 auto-skills × Obsidian 知识库双向桥梁配置一览")
    print(f"   配置保存文件: {CFG_PATH}")
    print("=" * 70)
    print(f"- 本地知识库路径 : {cfg.get('vault_path') or '<未绑定本地路径>'}")
    print(f"- 在线知识库地址 : {'已配置' if cfg.get('online_url') else '未配置'}")
    print(f"- 访问鉴权密钥   : {mask_token(cfg.get('access_token'))}")
    print(f"- 智能同步模式   : {cfg.get('sync_mode')} ({cfg.get('mode_description')})")
    print(f"- Git 仓库支持   : {'本地 Git 仓库' if cfg.get('is_git_backed') else '非 Git 或本地单机'}")
    print(f"- 监听同步文件夹 : {', '.join(cfg.get('sync_folders', []))}")
    print("=" * 70)
    print("💡 快捷命令指南：")
    print("  - 设置本地路径: python scripts/obsidian_bridge.py --set-vault 'D:\\YourVault'")
    print("  - 设置在线地址: python scripts/obsidian_bridge.py --set-online 'https://your-wiki.example.com'")
    print("  - 设置访问密钥: python scripts/obsidian_bridge.py --set-token '<your_token>' (留空可传 '')")
    print("  - 自动重新侦测: python scripts/obsidian_bridge.py --auto-detect")
    print("  - 导入所有技能: python scripts/obsidian_bridge.py --import-all")
    print("  - 导出技能笔记: python scripts/obsidian_bridge.py --export <skill_name>\n")


def _apply_cli_settings(args) -> int:
    """把一次命令中的显式修改应用到最新配置，保留其他客户端的设置。"""
    _validate_location()
    changes: List[str] = []
    with file_lock(CFG_PATH):
        previous = _read_existing_config()
        cfg = previous.copy() if previous is not None else auto_detect_obsidian_env()
        if args.clear_online:
            cfg.update(online_url="", access_token="")
            changes.append("已清空在线知识库地址与访问密钥")
        if args.set_vault is not None:
            value = args.set_vault.strip()
            if value != cfg.get("vault_path"):
                cfg.update(vault_path=value, is_git_backed=False, git_remote="")
            changes.append("本地知识库路径已更新" if value else "已清空本地知识库路径")
        if args.set_online is not None:
            cfg["online_url"] = args.set_online.strip()
            changes.append("在线知识库地址已更新" if cfg["online_url"] else "已清空在线知识库地址")
        if args.set_token is not None:
            cfg["access_token"] = args.set_token.strip()
            changes.append("访问密钥已更新" if cfg["access_token"] else "已清空访问密钥")
        if args.auto_detect:
            try:
                detected = auto_detect_obsidian_env(
                    explicit_vault=(cfg.get("vault_path") or "").strip() or None,
                    explicit_online_url=(cfg.get("online_url") or "").strip(),
                    explicit_token=(cfg.get("access_token") or "").strip())
            except ValueError:
                print("[ERROR] 自动探测失败，请用 --set-vault 核对本地知识库目录。", file=sys.stderr)
                return 2
            for key in ("enabled", "tag_filter", "sync_folders"):
                if key in cfg:
                    detected[key] = cfg[key]
            cfg.update(detected)
        _update_mode(cfg)
        if cfg != previous:
            if previous != _read_existing_config():
                print("[FAIL] 配置已被其他程序修改，请重新核对后重试。", file=sys.stderr)
                return 1
            if not save_config(cfg):
                print("[FAIL] 配置没有写入磁盘，以上改动未生效。", file=sys.stderr)
                return 1
    for message in changes:
        print(f"[OK] {message}")
    return 0


def main():
    parser = argparse.ArgumentParser(
        description="auto-skills 与 Obsidian 本地及在线知识库双向桥梁",
        epilog=(
            "⚠️ 只有 --status 是只读的；其余选项都会**改动配置或磁盘内容**。\n"
            "   其中 --clear-online 会清空在线地址与访问密钥（不可撤销），\n"
            "   --import-all / --export 会写入知识库或私有技能区。\n"
            "   不确定时先跑 --status 看现状。\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--status", action="store_true",
                        help="查看当前知识库配置与同步模式（只读）")
    parser.add_argument("--auto-detect", action="store_true",
                        help="[写] 重新触发自动环境探测并确定同步方式")
    parser.add_argument("--set-vault", nargs="?", const="",
                        help="[写] 设置或更改本地 Obsidian 知识库路径 (传空重置)")
    parser.add_argument("--set-online", nargs="?", const="",
                        help="[写] 设置在线知识库地址 (如 https://your-wiki.example.com，可留空)")
    parser.add_argument("--set-token", nargs="?", const="",
                        help="[写] 设置在线知识库访问密钥 / Bearer Token (可留空)")
    parser.add_argument("--clear-online", action="store_true",
                        help="[写·不可撤销] 清空在线知识库地址与访问密钥")
    parser.add_argument("--import-all", action="store_true",
                        help="[写] 从知识库扫描并导入 #skill 笔记至私有技能区")
    parser.add_argument("--export",
                        help="[写] 将指定技能导出为 Obsidian 笔记沉淀")

    args = parser.parse_args()
    try:
        if (args.clear_online or args.set_vault is not None or args.set_online is not None
                or args.set_token is not None or args.auto_detect):
            code = _apply_cli_settings(args)
            if code:
                return code
        elif args.import_all or args.export:
            load_config()
        else:
            print_bridge_status()
            return 0
    except (OSError, ValueError) as exc:
        print("[ERROR] 无法访问 Obsidian 配置（%s），保留原文件" % type(exc).__name__, file=sys.stderr)
        return 1

    if args.status:
        print_bridge_status()
        sys.exit(0)

    if args.import_all:
        imported, errors = import_skills_from_obsidian()
        if errors:
            print(f"[FAIL] 导入未完成：{len(imported)} 个成功、{len(errors)} 项失败"
                  f"（明细见上）。", file=sys.stderr)
            sys.exit(1)
        sys.exit(0)

    if args.export:
        if not export_skill_to_obsidian(args.export):
            print("[FAIL] 导出未全部完成，未写入的目标见上方 [FAIL] 明细。",
                  file=sys.stderr)
            sys.exit(1)
        sys.exit(0)

    # 默认打印状态
    print_bridge_status()


if __name__ == "__main__":
    configure_cli_streams()
    sys.exit(main())
