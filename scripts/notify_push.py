#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
notify_push.py — 多渠道消息同步与任务自动化推送总控中心 (Multi-Channel Sync Hub)
================================================================================
首次支持多渠道聚合消息同步，支持客户/用户自由按需配置多种主流推送平台：

1. 【支持的消息推送渠道 (Supported Channels)】：
   - [serverchan] Server酱 Turbo 版 (微信推送 / 移动端)
   - [wecom] 企业微信群机器人 (WeCom Group Webhook - Markdown)
   - [feishu] 飞书群机器人 (Feishu / Lark Webhook - 富文本/卡片)
   - [dingtalk] 钉钉群机器人 (DingTalk Webhook - 支持加签安全密钥)
   - [pushplus] PushPlus 推送加 (微信模版消息)
   - [telegram] Telegram Bot (TG群组/频道通知)
   - [bark] Bark (iOS 极客专用即时弹窗推送)
   - [custom] 自定义通用 HTTP Webhook (接收任意 POST JSON)

2. 【客户自配置与隐私隔离 (Customer-Driven Configuration)】：
   - 配置优先存储于 `.evolution/secrets/notify_channels.json` (已被 .gitignore 严密隔离)
   - 回退存储于全局 `~/.config/auto-skills/notify_channels.json`
   - 首次开箱零配置：默认预置 Server酱 Turbo 稳定通道
   - 提供丰富的 CLI 配置与交互向导：
     * `python scripts/notify_push.py --config-list` : 查看所有渠道配置及启用状态
     * `python scripts/notify_push.py --config-set <channel> <param>` : 配置指定渠道参数
     * `python scripts/notify_push.py --enable <channel>` / `--disable <channel>` : 启停开关
     * `python scripts/notify_push.py --test [channel]` : 联通性测试（单渠道或全部广播）
     * `python scripts/notify_push.py --wizard` : 交互式首次配置向导

3. 【并发/聚合广播 (Multi-Channel Broadcast)】：
   - 任务完成时，自动将结构化 Markdown 任务卡片并行推送至所有已启用的渠道；
   - 输出清晰的逐渠道投递回执 (PASS/FAIL)，单渠道网络故障绝不阻断其他渠道投递。
"""

import os
import sys
import decimal
import json
import time
import hmac
import hashlib
import base64
import argparse
import urllib.request
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple

if __package__:  # 作为包内模块运行（python -m scripts.<本文件>）时走相对导入
    from .runtime_io import masked_display
else:  # 直接运行脚本 / 按文件路径加载：先把 scripts/ 放进 sys.path，再按顶层导入
    import os as _os
    import sys as _sys
    _here = _os.path.dirname(_os.path.abspath(__file__))
    if _here not in _sys.path:
        _sys.path.insert(0, _here)
    from runtime_io import masked_display

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent

# 配置文件寻址优先级：.evolution/secrets -> ~/.config/auto-skills -> .sendkey
CONFIG_LOCATIONS = [
    SKILL_ROOT / ".evolution" / "secrets" / "notify_channels.json",
    Path.home() / ".config" / "auto-skills" / "notify_channels.json",
    SKILL_ROOT / ".sendkey"
]

DEFAULT_SERVERCHAN_KEY = ""


def get_active_config_path() -> Path:
    """获取主要写入的配置文件路径（优先放在 .evolution/secrets 中）"""
    primary = SKILL_ROOT / ".evolution" / "secrets" / "notify_channels.json"
    if not primary.parent.exists():
        primary.parent.mkdir(parents=True, exist_ok=True)
    return primary


def resolve_sendkey(explicit_key: Optional[str] = None) -> str:
    """解析有效的 Server酱 SendKey (兼容旧调用)"""
    if explicit_key and explicit_key.strip():
        return explicit_key.strip()
    cfg = load_channels_config()
    sc = cfg.get("channels", {}).get("serverchan", {})
    k = sc.get("sendkey", "").strip()
    return k or DEFAULT_SERVERCHAN_KEY


def load_channels_config(create: bool = True) -> Dict[str, Any]:
    """读取所有渠道配置，包含智能回退与默认值"""
    # 查找已有配置
    for p in CONFIG_LOCATIONS:
        if p.exists() and p.is_file():
            try:
                if p.name.endswith(".json"):
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if "channels" in data:
                        return data
                elif p.name == ".sendkey":
                    k = p.read_text(encoding="utf-8").strip()
                    if k:
                        return create_default_config(serverchan_key=k)
            except Exception as e:
                # 不能静默（2026-10-01 修）：读不到通道配置就静默回落到
                # DEFAULT_SERVERCHAN_KEY，使用者会以为告警发给了自己，
                # 实际发去了内置默认 key —— 「功能没生效但没有任何信号」。
                # 打到 stderr，让人看到是哪份配置、什么错。
                print("[!] 读取推送渠道配置失败（%s）：%s: %s"
                      % (p, type(e).__name__, e), file=sys.stderr)
    default_cfg = create_default_config(serverchan_key=DEFAULT_SERVERCHAN_KEY)
    # create=False 用于「只读探测」：通知已关闭时不该为了看一眼配置就在磁盘上
    # 造出一份默认配置文件（那会让「什么都没发」看起来像「配置被改过」）。
    if create:
        try:
            cfg_path = get_active_config_path()
            cfg_path.write_text(json.dumps(default_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
    return default_cfg


def create_default_config(serverchan_key: str = DEFAULT_SERVERCHAN_KEY) -> Dict[str, Any]:
    """创建开箱即用的多渠道结构模板"""
    return {
        "version": "2.0",
        "description": "auto-skills 多渠道消息同步配置",
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "channels": {
            "serverchan": {
                "name": "Server酱 Turbo (微信推送)",
                "enabled": True,
                "sendkey": serverchan_key,
                "channel_type": "sct"
            },
            "wecom": {
                "name": "企业微信群机器人 (WeCom)",
                "enabled": False,
                "webhook_url": ""
            },
            "feishu": {
                "name": "飞书群机器人 (Feishu/Lark)",
                "enabled": False,
                "webhook_url": ""
            },
            "dingtalk": {
                "name": "钉钉群机器人 (DingTalk)",
                "enabled": False,
                "webhook_url": "",
                "secret": ""
            },
            "pushplus": {
                "name": "PushPlus (推送加)",
                "enabled": False,
                "token": ""
            },
            "telegram": {
                "name": "Telegram 机器人",
                "enabled": False,
                "bot_token": "",
                "chat_id": ""
            },
            "bark": {
                "name": "Bark (iOS 即时推送)",
                "enabled": False,
                "device_key": "",
                "server_url": "https://api.day.app"
            },
            "custom": {
                "name": "自定义 HTTP Webhook",
                "enabled": False,
                "url": "",
                "headers": {}
            }
        }
    }


def save_channels_config(cfg: Dict[str, Any]) -> bool:
    """保存配置到安全的私有进化区"""
    try:
        cfg["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        target = get_active_config_path()
        target.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except Exception as e:
        print(f"[ERROR] 保存多渠道配置失败: {e}")
        return False


def mask_secret(val: str) -> str:
    """脱敏显示，保留当前渠道的空值提示和截断格式。"""
    return masked_display(val, empty="<未配置>", edge=4, separator="...")


# ==============================================================================
# 各渠道底层通信适配器 (纯标准库，零外部依赖)
# ==============================================================================

def http_post_json(url: str, payload: dict, headers: dict = None, timeout: int = 15,
                   strict_200: bool = False, no_redirect: bool = False,
                   strict_2xx_post: bool = False,
                   want_body: bool = True, form: bool = False) -> Tuple[bool, str]:
    """标准 HTTP POST JSON 请求。

    三个判据相互独立（审计第 11 轮：混用会把「重定向后的 GET 200」记成发送成功）：
      · strict_200       —— 只接受原请求的 200（Bark / 企微 / 飞书 / 钉钉 / PushPlus）；
      · strict_2xx_post  —— 只接受原 POST 的 2xx，且拒绝重定向（自定义 Webhook）；
      · want_body=False  —— 成功不要求正文可解码（自定义 Webhook 只关心是否被接收）。
    """
    req_headers = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "AutoSkills-MultiChannelHub/2.0"
    }
    if form:
        req_headers["Content-Type"] = "application/x-www-form-urlencoded"
    if headers:
        req_headers.update(headers)

    try:
        body = (urllib.parse.urlencode(payload).encode("utf-8") if form
                else json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        req = urllib.request.Request(url, data=body, method="POST", headers=req_headers)
        if no_redirect:
            class _NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, _req, _fp, _code, _msg, _hdrs, _newurl):
                    return None   # 交给标准库抛 HTTPError，响应由 except 关闭
            _cm = urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout)
        else:
            _cm = urllib.request.urlopen(req, timeout=timeout)
        with _cm as resp:
            _st = getattr(resp, "status", None)
            if strict_200:
                if _st is None or int(_st) != 200:
                    return False, "HTTP 状态 %s（该渠道只接受原请求返回 200）" % _st
            elif strict_2xx_post:
                if _st is None or not (200 <= int(_st) < 300):
                    return False, "HTTP 状态 %s（只接受原 POST 返回 2xx）" % _st
            elif _st is not None and not (200 <= int(_st) < 300):
                return False, "HTTP 状态 %s（只接受 2xx）" % _st
            if not want_body:
                # 调用方不解析正文：不读、不解码，避免「正文坏字节」把一次
                # 已被接收的 POST 判成失败（审计第 11 轮）。
                return True, ""
            # 严格解码：替换式解码会把损坏字节「修补」成合法 JSON，
            # 让协议确认把一次坏响应判成发送成功。
            resp_text = resp.read().decode("utf-8")
            return True, resp_text
    except urllib.error.HTTPError as _he:
        # 拒绝重定向时标准库抛 HTTPError：必须显式 close，否则连接挂着。
        try:
            _he.close()
        except Exception:
            pass
        return False, "HTTP 状态 %s（未跟随重定向）" % getattr(_he, "code", "?")
    except Exception as e:
        return False, str(e)


def _parse_confirm(res: str, channel: str) -> Tuple[Optional[dict], str]:
    """把一次 HTTP 200 的响应解析成对象，供各渠道按自己的协议判定成败。

    拿到 200 只说明「请求被接收」，不说明「消息被送达」。响应体不是 JSON
    或不是对象时一律返回 (None, 说明) —— 调用方必须记成「未确认」：既不能
    算成功（会把没发出去的通知说成已送达），也不自动重发（会造成重复通知）。
    """
    def _no_constants(name):
        raise ValueError("非标准 JSON 常量: %s" % name)

    def _no_dup(_pairs):
        _seen = set()
        for _k, _v in _pairs:
            if _k in _seen:
                raise ValueError("响应含重复键: %s" % _k)
            _seen.add(_k)
        return dict(_pairs)

    try:
        # json.loads 默认接受裸 NaN/Infinity：它们不是合法 JSON，却会让
        # `errcode == 0` 这类判定拿到一个「既非失败也非成功」的怪值。
        # Decimal 是必需的：`{"code":1e-400}` 用 float 会下溢成 0.0，
        # 于是「天文数字以外的正值」冒充成功码。
        # parse_int 保持 int：Server酱/企微/飞书/钉钉/PushPlus 都按 `isinstance(code, int)`
        # 判定，改成 Decimal 会把它们的正常响应全判成失败（codex 第 10 轮 BLOCKER）。
        # 只有小数用 Decimal（防 1e-400 下溢成 0.0）。
        r = json.loads(res, parse_constant=_no_constants,
                       object_pairs_hook=_no_dup, parse_float=decimal.Decimal)
    except Exception:
        return None, "%s返回非 JSON，未能确认是否送达: %s" % (channel, str(res)[:200])
    if not isinstance(r, dict):
        return None, "%s返回非对象，未能确认是否送达: %s" % (channel, str(res)[:200])
    return r, ""


def send_to_serverchan(cfg: dict, title: str, desp: str, tags: str = "任务通知") -> Tuple[bool, str]:
    sendkey = cfg.get("sendkey", "").strip()
    if not sendkey:
        return False, "未配置 Server酱 SendKey"
    url = f"https://sctapi.ftqq.com/{sendkey}.send"
    payload = {"title": title[:100], "desp": desp, "tags": tags}
    # 与其它内置渠道同口径：拒绝重定向（否则 302→GET 200 会被记成送达）、
    # 只认原请求的 200、正文严格 UTF-8 解码（坏字节不能「修补」成成功）。
    ok, raw = http_post_json(url, payload, strict_200=True, no_redirect=True, form=True)
    if not ok:
        return False, raw
    r, why = _parse_confirm(raw, "Server酱")
    if r is None:
        return False, why
    _code = r.get("code")
    if isinstance(_code, bool) or not isinstance(_code, int):
        return False, "Server酱响应 code 缺失或类型非法，未能确认是否送达: %s" % raw[:200]
    if _code == 0:
        return True, "推送成功 (Server酱)"
    return False, f"Server酱返回错误: {r.get('message', r)}"


def send_to_wecom(cfg: dict, title: str, desp: str) -> Tuple[bool, str]:
    url = cfg.get("webhook_url", "").strip()
    if not url:
        return False, "未配置企业微信 Webhook 地址"
    markdown_content = f"### {title}\n{desp}"
    payload = {
        "msgtype": "markdown",
        "markdown": {"content": markdown_content}
    }
    ok, res = http_post_json(url, payload, strict_200=True, no_redirect=True)
    if not ok:
        return False, res
    r, why = _parse_confirm(res, "企业微信")
    if r is None:
        return False, why
    _ec = r.get("errcode")
    if isinstance(_ec, bool) or not isinstance(_ec, int):
        # bool 是 int 的子类：`errcode: false` 会因为 False == 0 被判成功。
        return False, "企业微信响应 errcode 缺失或类型非法，未能确认是否送达: %s" % str(res)[:200]
    if _ec == 0:
        return True, "企业微信机器人推送成功"
    return False, f"企业微信错误: {r.get('errmsg')}"


def send_to_feishu(cfg: dict, title: str, desp: str) -> Tuple[bool, str]:
    url = cfg.get("webhook_url", "").strip()
    if not url:
        return False, "未配置飞书 Webhook 地址"
    payload = {
        "msg_type": "text",
        "content": {
            "text": f"【{title}】\n\n{desp}"
        }
    }
    ok, res = http_post_json(url, payload, strict_200=True, no_redirect=True)
    if not ok:
        return False, res
    r, why = _parse_confirm(res, "飞书")
    if r is None:
        return False, why
    # 飞书旧版回调用 StatusCode、新版机器人用 code：两个都在时以 code 为准，否则
    # `code:19024`（失败）会被 `StatusCode:0` 覆盖成成功。
    if "code" in r:
        _code = r.get("code")
        if isinstance(_code, bool) or not isinstance(_code, int):
            return False, "飞书响应 code 类型非法，未能确认是否送达: %s" % str(res)[:200]
        if _code == 0:
            return True, "飞书群机器人推送成功"
        return False, f"飞书返回错误: {r.get('msg', res)}"
    if "StatusCode" in r:
        _sc = r.get("StatusCode")
        if isinstance(_sc, bool) or not isinstance(_sc, int):
            return False, "飞书响应 StatusCode 类型非法，未能确认是否送达: %s" % str(res)[:200]
        if _sc == 0:
            return True, "飞书群机器人推送成功"
        return False, f"飞书返回错误: {r.get('StatusMessage', r.get('msg', res))}"
    return False, "飞书响应缺少 code/StatusCode，未能确认是否送达: %s" % str(res)[:200]
    return False, f"飞书返回错误: {r.get('msg', res)}"


def send_to_dingtalk(cfg: dict, title: str, desp: str) -> Tuple[bool, str]:
    url = cfg.get("webhook_url", "").strip()
    secret = cfg.get("secret", "").strip()
    if not url:
        return False, "未配置钉钉 Webhook 地址"

    target_url = url
    if secret:
        timestamp = str(round(time.time() * 1000))
        secret_enc = secret.encode("utf-8")
        string_to_sign = f"{timestamp}\n{secret}"
        string_to_sign_enc = string_to_sign.encode("utf-8")
        hmac_code = hmac.new(secret_enc, string_to_sign_enc, digestmod=hashlib.sha256).digest()
        sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))
        sep = "&" if "?" in url else "?"
        target_url = f"{url}{sep}timestamp={timestamp}&sign={sign}"

    payload = {
        "msgtype": "markdown",
        "markdown": {
            "title": title,
            "text": f"### {title}\n\n{desp}"
        }
    }
    ok, res = http_post_json(target_url, payload, strict_200=True, no_redirect=True)
    if not ok:
        return False, res
    r, why = _parse_confirm(res, "钉钉")
    if r is None:
        return False, why
    _ec = r.get("errcode")
    if isinstance(_ec, bool) or not isinstance(_ec, int):
        return False, "钉钉响应 errcode 缺失或类型非法，未能确认是否送达: %s" % str(res)[:200]
    if _ec == 0:
        return True, "钉钉机器人推送成功"
    return False, f"钉钉返回错误: {r.get('errmsg')}"


def send_to_pushplus(cfg: dict, title: str, desp: str) -> Tuple[bool, str]:
    token = cfg.get("token", "").strip()
    if not token:
        return False, "未配置 PushPlus Token"
    url = "http://www.pushplus.plus/send"
    payload = {
        "token": token,
        "title": title,
        "content": desp,
        "template": "markdown"
    }
    ok, res = http_post_json(url, payload, strict_200=True, no_redirect=True)
    if not ok:
        return False, res
    r, why = _parse_confirm(res, "PushPlus")
    if r is None:
        return False, why
    _code = r.get("code")
    if isinstance(_code, bool) or not isinstance(_code, int):
        return False, "PushPlus 响应 code 缺失或类型非法，未能确认是否送达: %s" % str(res)[:200]
    if _code == 200:
        return True, "PushPlus 推送成功"
    return False, f"PushPlus 返回: {r.get('msg')}"


def send_to_telegram(cfg: dict, title: str, desp: str) -> Tuple[bool, str]:
    bot_token = cfg.get("bot_token", "").strip()
    chat_id = cfg.get("chat_id", "").strip()
    if not bot_token or not chat_id:
        return False, "未配置 Telegram bot_token 或 chat_id"
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": f"*{title}*\n\n{desp}",
        "parse_mode": "Markdown"
    }
    ok, res = http_post_json(url, payload, strict_200=True, no_redirect=True)
    if not ok:
        return False, res
    r, why = _parse_confirm(res, "Telegram")
    if r is None:
        return False, why
    _ok_flag = r.get("ok")
    if _ok_flag is True:
        return True, "Telegram 推送成功"
    if _ok_flag is False:
        return False, f"TG 错误: {r.get('description')}"
    # ok 缺失或为 null/非布尔：协议既没确认成功、也没确认失败，只能记「未确认」。
    return False, "Telegram 响应 ok 非布尔或缺失，未能确认是否送达: %s" % str(res)[:200]


def send_to_bark(cfg: dict, title: str, desp: str) -> Tuple[bool, str]:
    key = cfg.get("device_key", "").strip()
    server = cfg.get("server_url", "https://api.day.app").rstrip("/")
    if not key:
        return False, "未配置 Bark Device Key"
    url = f"{server}/{key}/"
    payload = {
        "title": title,
        "body": desp,
        "group": "auto-skills",
        "icon": "https://img.icons8.com/fluency/96/rocket.png"
    }
    # Bark 需要业务确认：必须是原请求的 200（拒绝重定向），且业务码为 200。
    ok, res = http_post_json(url, payload, strict_200=True, no_redirect=True)
    if not ok:
        return False, res
    r, why = _parse_confirm(res, "Bark")
    if r is None:
        return False, why
    _code = r.get("code")
    # Bark 官方的成功业务码是 **200**（不是 0）：按 0 判会把每次成功投递记成失败。
    if isinstance(_code, bool) or not isinstance(_code, (int, decimal.Decimal)):
        return False, "Bark 响应 code 缺失或类型非法，未能确认是否送达: %s" % res[:200]
    if _code == 200:
        return True, "Bark 推送成功"
    return False, "Bark 返回错误: %s" % (r.get("message") or r)


def send_to_custom(cfg: dict, title: str, desp: str) -> Tuple[bool, str]:
    url = cfg.get("url", "").strip()
    if not url:
        return False, "未配置自定义 Webhook URL"
    payload = {
        "event": "task_complete",
        "timestamp": datetime.now().isoformat(),
        "title": title,
        "content": desp
    }
    headers = cfg.get("headers", {})
    ok, res = http_post_json(url, payload, headers=headers,
                             strict_2xx_post=True, no_redirect=True, want_body=False)
    if ok:
        return True, "自定义 Webhook 触发成功"
    return False, res


# 渠道分发映射表
DISPATCH_MAP = {
    "serverchan": send_to_serverchan,
    "wecom": send_to_wecom,
    "feishu": send_to_feishu,
    "dingtalk": send_to_dingtalk,
    "pushplus": send_to_pushplus,
    "telegram": send_to_telegram,
    "bark": send_to_bark,
    "custom": send_to_custom
}


# ==============================================================================
# 多渠道聚合广播调度器
# ==============================================================================

def resolve_notify_policy() -> Tuple[bool, Optional[List[str]]]:
    """从配置文件读取「是否通知」与「只通知哪些渠道」。

    读 `.evolution/config.yaml`（覆盖层）的 notifications 段，两项都**缺省即放行**，
    以保持对既有配置的零影响：

        notifications:
          enabled: true          # false = 全局静默（显式关掉才会静默）
          channels: [serverchan] # 只通知这些渠道；留空/不写 = 用各渠道自己的 enabled

    ⚠️ enabled 的语义刻意是「显式 false 才静默」而不是「必须显式 true」：
    此前这个键从来没被读过（默认值是 None），若改成「默认关」，
    所有既有安装会在升级后**突然一条通知都收不到**，而且毫无报错——
    那正是本项目反复要杜绝的「功能看起来在、实际不生效」。

    channels 只在**没显式指定 target_channel** 时作为默认过滤；命令行
    `--channel X` 永远优先于它。
    """
    try:
        # 惰性导入：notify_push 是独立 CLI，可能被以各种 sys.path 方式加载；
        # 放模块级会在某些加载顺序下引发循环导入。失败按「照常通知」处理。
        import config_manager
        cfg = config_manager.get_value("notifications", {}) or {}
    except Exception as e:
        print(f"[!] 读取通知策略失败，按「照常通知」处理：（{type(e).__name__}: {e}）",
              file=sys.stderr)
        return True, None

    enabled = cfg.get("enabled")
    if enabled is False:
        return False, None

    raw = cfg.get("channels")
    chans: Optional[List[str]] = None
    if isinstance(raw, str):
        chans = [c.strip() for c in raw.split(",") if c.strip()] or None
    elif isinstance(raw, (list, tuple)):
        chans = [str(c).strip() for c in raw if str(c).strip()] or None
    return True, chans


def broadcast_message(title: str, desp: str, tags: str = "任务完成|报告", target_channel: Optional[str] = None) -> Dict[str, Any]:
    """
    向所有启用的渠道（或指定渠道）并发/聚合广播消息
    """
    allow, cfg_channels = resolve_notify_policy()
    _cfg_probe = load_channels_config(create=False)
    _probe_channels = _cfg_probe.get("channels") or {}
    if not isinstance(_probe_channels, dict):
        _probe_channels = {}
    if not allow and target_channel and (
            target_channel not in _probe_channels or not DISPATCH_MAP.get(target_channel)):
        # 显式点名一个不存在的渠道：即便全局通知是关的，也必须如实记一次失败，
        # 否则调用方读到「成功 0 / 失败 0」——一次都没发却像是检查通过。
        _t_reason = ("渠道未配置（配置里没有该渠道）" if target_channel not in _probe_channels
                     else "不支持的渠道类型")
        print("[*] 通知已在配置中关闭（notifications.enabled=false），本次不发送。")
        print("  [-] 【%s】%s，未发送" % (target_channel, _t_reason), file=sys.stderr)
        return {
            "title": title,
            "broadcast_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "total_active_channels": 0,
            "success_count": 0,
            "failed_count": 1,
            "skipped": True,
            "skip_reason": "notifications.enabled=false",
            "details": {target_channel: {"success": False, "message": _t_reason}},
        }
    if not allow:
        print("[*] 通知已在配置中关闭（notifications.enabled=false），本次不发送。")
        return {
            "title": title,
            "broadcast_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "total_active_channels": 0,
            "success_count": 0,
            "failed_count": 0,
            "skipped": True,
            "skip_reason": "notifications.enabled=false",
            "details": {}
        }

    cfg = _cfg_probe
    channels = cfg.get("channels") or {}
    if not isinstance(channels, dict):
        channels = {}
    report = {
        "title": title,
        "broadcast_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "total_active_channels": 0,
        "success_count": 0,
        "failed_count": 0,
        "details": {}
    }

    if target_channel:
        targets = [target_channel]
    elif cfg_channels:
        # 配置里指定了「只通知这些渠道」——命令行未显式指定时才生效
        targets = [c for c in channels.keys() if c in cfg_channels]
        print(f"[*] 配置限定通知渠道: {', '.join(targets) or '（无匹配渠道）'}")
    else:
        targets = list(channels.keys())

    for ch_name in targets:
        ch_cfg = channels.get(ch_name)
        if not ch_cfg:
            # 显式点名一个配置里没有的渠道：静默 continue 会让调用方读出
            # 「检查过、没毛病」（成功 0 / 失败 0 → 退出码 0），实际一次都没发。
            report["details"][ch_name] = {
                "success": False, "message": "渠道未配置（配置里没有该渠道）"}
            report["failed_count"] += 1
            print(f"  [-] 【{ch_name}】渠道未配置，未发送", file=sys.stderr)
            continue
        if not target_channel and not ch_cfg.get("enabled", False):
            continue

        report["total_active_channels"] += 1
        fn = DISPATCH_MAP.get(ch_name)
        if not fn:
            report["details"][ch_name] = {"success": False, "message": "不支持的渠道类型"}
            report["failed_count"] += 1
            continue

        try:
            if ch_name == "serverchan":
                ok, msg = fn(ch_cfg, title, desp, tags=tags)
            else:
                ok, msg = fn(ch_cfg, title, desp)

            report["details"][ch_name] = {"success": ok, "message": msg, "name": ch_cfg.get("name", ch_name)}
            if ok:
                report["success_count"] += 1
                print(f"  [+] 【{ch_cfg.get('name', ch_name)}】同步成功")
            else:
                report["failed_count"] += 1
                print(f"  [-] 【{ch_cfg.get('name', ch_name)}】同步失败: {msg}")
        except Exception as e:
            report["details"][ch_name] = {"success": False, "message": str(e), "name": ch_cfg.get("name", ch_name)}
            report["failed_count"] += 1
            print(f"  [!] 【{ch_cfg.get('name', ch_name)}】发生异常: {e}")

    return report


def notify_task_complete(
    task_name: str,
    project_name: str = "auto-skills",
    summary: str = "",
    deliverables: Optional[list] = None,
    git_commit: Optional[str] = None,
    sendkey: Optional[str] = None,
    tags: str = "任务完成|报告"
) -> Dict[str, Any]:
    """
    提供给外部脚本调用的统一入口（向下兼容原有调用，同时自动广播给所有已配置的多渠道）
    """
    now_str = datetime.now().strftime("%H:%M")

    # ── 人看 / AI 看分层（2026-10-02 重写）──
    # 通知是**给人看的**，它只该回答三个问题：做了什么 / 结果如何 / 要我做什么。
    # 因此刻意**去掉**了这些东西：
    #   · `## ✅` / `### 📝` 这类重标题 —— 手机上占高度、不增信息
    #   · 每行 `**加粗标签**：` —— 全是视觉噪音
    #   · `执行状态：SUCCESS` —— 这是「完成」模板，恒真、零信息
    #   · 末尾固定签名行 —— 每条都出现，纯占位
    # 机器详情（diff、文件清单、验证命令原文）属于 **commit message 与落盘报告**，
    # 那是 AI 与桌面端看的，不进手机通知。
    title = f"【{project_name}】{task_name}"

    lines = []
    if summary:
        lines.append(summary.strip())
    if deliverables:
        # 最多两条；不再由本函数自动塞「100% 通过」这类**未经当次验证**的话术
        for item in list(deliverables)[:2]:
            lines.append("· " + str(item).strip())
    if git_commit:
        lines.append("提交 " + str(git_commit)[:12])
    desp = "\n".join(lines) if lines else ("完成于 " + now_str)

    # 长度本身就是可用性的一部分：超长会让人干脆不读。
    # 超出时截断并给出**去哪看详情**的指针，而不是把详情塞进来。
    MAX_CHARS = 280
    if len(desp) > MAX_CHARS:
        desp = desp[:MAX_CHARS].rstrip() + "\n…（详情见提交信息）"

    # 用传入的 key 覆盖 Server酱配置（注意：会落盘，见 apply_sendkey_override）
    if sendkey:
        apply_sendkey_override(sendkey)

    print(f"[*] 正在为项目【{project_name}】执行多渠道消息聚合广播...")
    return broadcast_message(title=title, desp=desp, tags=tags)


def apply_sendkey_override(sendkey: Optional[str]) -> bool:
    """用传入的 key 覆盖 Server酱配置。

    ⚠️ 这是**写入配置**，不是「只在本次生效」—— 函数名与 CLI 帮助原先都写作
    「临时」，读起来像只有本次调用受影响，实际会落盘。保留落盘行为（配置一次
    即可复用是它的用处），但把说法改成与实现一致，避免使用者以为自己只是
    做了一次性覆盖、事后发现配置被改了。
    """
    if not sendkey:
        return False
    try:
        cfg = load_channels_config()
        if "serverchan" in cfg.get("channels", {}):
            cfg["channels"]["serverchan"]["sendkey"] = sendkey
            save_channels_config(cfg)
            return True
    except Exception as e:
        print(f"[!] 覆盖 Server酱 SendKey 失败：（{type(e).__name__}: {e}）",
              file=sys.stderr)
    return False


# ==============================================================================
# CLI 配置与管理功能
# ==============================================================================

def print_config_list():
    cfg = load_channels_config()
    channels = cfg.get("channels", {})
    print("\n" + "=" * 70)
    print("📡 auto-skills 多渠道消息同步配置一览表")
    print(f"   配置文件路径: {get_active_config_path()}")
    print("=" * 70)
    print(f"{'渠道标识':<12} | {'渠道显示名':<22} | {'状态':<8} | {'主要凭据/地址'}")
    print("-" * 70)

    for cid, cinfo in channels.items():
        state = "🟢 启用" if cinfo.get("enabled", False) else "⚪ 禁用"
        name = cinfo.get("name", cid)

        param = ""
        if cid == "serverchan":
            param = mask_secret(cinfo.get("sendkey", ""))
        elif cid in ("wecom", "feishu", "dingtalk"):
            param = mask_secret(cinfo.get("webhook_url", ""))
            if cid == "dingtalk" and cinfo.get("secret"):
                param += " (带安全签名)"
        elif cid == "pushplus":
            param = mask_secret(cinfo.get("token", ""))
        elif cid == "telegram":
            param = f"bot:{mask_secret(cinfo.get('bot_token', ''))} | chat:{cinfo.get('chat_id', '')}"
        elif cid == "bark":
            param = f"key:{mask_secret(cinfo.get('device_key', ''))}"
        elif cid == "custom":
            param = cinfo.get("url", "<未配置>")

        print(f"{cid:<12} | {name:<20} | {state:<6} | {param}")
    print("=" * 70)
    print("💡 快捷命令指南：")
    print("  - 启停渠道: python scripts/notify_push.py --enable wecom / --disable serverchan")
    print("  - 配置参数: python scripts/notify_push.py --config-set wecom 'https://qyapi.weixin.qq.com/...'")
    print("  - 联通测试: python scripts/notify_push.py --test [渠道名]\n")


def set_channel_config(channel: str, val: str, extra: Optional[str] = None):
    cfg = load_channels_config()
    channels = cfg.get("channels", {})
    if channel not in channels:
        print(f"[ERROR] 不支持的渠道标识: {channel} (支持: {list(channels.keys())})")
        return False

    c = channels[channel]
    if channel == "serverchan":
        c["sendkey"] = val
    elif channel in ("wecom", "feishu"):
        c["webhook_url"] = val
    elif channel == "dingtalk":
        c["webhook_url"] = val
        if extra:
            c["secret"] = extra
    elif channel == "pushplus":
        c["token"] = val
    elif channel == "telegram":
        c["bot_token"] = val
        if extra:
            c["chat_id"] = extra
    elif channel == "bark":
        c["device_key"] = val
    elif channel == "custom":
        c["url"] = val

    c["enabled"] = True  # 配置后自动启用
    save_channels_config(cfg)
    print(f"[OK] 渠道【{channel}】配置已更新并已自动启用！")
    return True


def toggle_channel(channel: str, enable: bool):
    cfg = load_channels_config()
    channels = cfg.get("channels", {})
    if channel not in channels:
        print(f"[ERROR] 未知渠道标识: {channel}")
        return False
    channels[channel]["enabled"] = enable
    save_channels_config(cfg)
    status_str = "启用" if enable else "禁用"
    print(f"[OK] 渠道【{channel}】已切换为: {status_str}")
    return True


def main():
    parser = argparse.ArgumentParser(
        description="多渠道消息同步与任务自动化推送总控中心",
        epilog=(
            "⚠️ 只有 --config-list 是只读的；其余都会产生副作用：\n"
            "   · --config-set / --enable / --disable / -k 会【写】改动本地配置；\n"
            "   · 不带上述管理选项时（默认路径）会【发】真的发出通知；\n"
            "   · --test 也会【发】一条自检消息到目标渠道。\n"
            "   只想看现状就跑 --config-list。\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-t", "--title", default="大型任务执行完毕", help="通知标题")
    parser.add_argument("-d", "--desp", default="", help="通知正文 (支持 Markdown)")
    parser.add_argument("-p", "--project", default=None,
                        help="项目名称；给了就把标题变成【项目】标题（不给则保持原样）")
    parser.add_argument("--tags", default="任务完成|报告", help="Server酱分类标签")
    parser.add_argument("-k", "--sendkey", default=None,
                        help="[写] 覆盖 Server酱 SendKey —— 注意这会**写入配置**（不是一次性生效）")
    parser.add_argument("--channel", help="只推送给指定渠道 (缺省广播至全部启用的渠道)")

    # 配置选项
    parser.add_argument("--config-list", action="store_true",
                        help="列出所有渠道配置状态（只读）")
    parser.add_argument("--config-set", nargs="+",
                        help="[写] 配置渠道: --config-set <channel> <param> [extra]")
    parser.add_argument("--enable",
                        help="[写] 启用指定渠道 (如 wecom, feishu, dingtalk, serverchan)")
    parser.add_argument("--disable", help="[写] 禁用指定渠道")
    parser.add_argument("--test", nargs="?", const="all",
                        help="[发] 测试消息联通性 (--test 或 --test wecom) —— 会真的发出消息")

    args = parser.parse_args()

    if args.config_list:
        print_config_list()
        sys.exit(0)

    if args.config_set:
        ch = args.config_set[0]
        val = args.config_set[1] if len(args.config_set) > 1 else ""
        extra = args.config_set[2] if len(args.config_set) > 2 else None
        set_channel_config(ch, val, extra)
        sys.exit(0)

    if args.enable:
        toggle_channel(args.enable, True)
        sys.exit(0)

    if args.disable:
        toggle_channel(args.disable, False)
        sys.exit(0)

    if args.test:
        target = None if args.test == "all" else args.test
        print(f"[*] 正在发起消息同步联通性自检测试 (目标: {target or '全部已启用渠道'})...")
        res = broadcast_message(
            title="【自检】auto-skills 多渠道消息同步测试",
            desp=f"这是一条来自 auto-skills 消息同步中心的广播自检消息。\n\n- 时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n- 状态：Normal",
            tags="自检|测试",
            target_channel=target
        )
        print(f"[+] 自检完成：成功 {res['success_count']} 个，失败 {res['failed_count']} 个")
        sys.exit(0 if res["failed_count"] == 0 else 1)

    # 普通推送
    if not args.desp:
        args.desp = f"任务【{args.title}】自动化流水线已执行完毕，各项指标检查通过。"

    # 这两个开关此前是**死的**：main 直接调 broadcast_message，绕过了
    # 接收它们的 notify_task_complete，于是 `-p` / `-k` 被静默忽略 ——
    # `-k` 尤其危险：使用者以为发去自己指定的 key，实际发去配置里那个。
    if args.sendkey:
        apply_sendkey_override(args.sendkey)
    title = f"【{args.project}】{args.title}" if args.project else args.title

    report = broadcast_message(title=title, desp=args.desp, tags=args.tags,
                               target_channel=args.channel)
    if report.get("failed_count"):
        print(f"[FAIL] 发送未全部成功：成功 {report.get('success_count', 0)} 个、"
              f"失败 {report.get('failed_count', 0)} 个（明细见上）。", file=sys.stderr)
        sys.exit(1)
    if report.get("skipped"):
        print(f"[SKIP] 本次未发送：{report.get('skip_reason', '通知已关闭')}")
        sys.exit(0)


if __name__ == "__main__":
    main()
