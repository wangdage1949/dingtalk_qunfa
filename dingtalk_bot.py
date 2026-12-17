#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
钉钉群机器人消息群发工具（外部 JSON 配置版 / 零第三方依赖）

配置全部放在同目录的 robots.json 里，改配置不用改代码：
  * 新增/删除群：编辑 robots.json 的 robots 数组
  * 暂停某个群：把该群的 enabled 改成 false
  * 换 token / 密钥：直接改对应字段
  * 指定配置文件：--config 其他路径.json

支持消息类型：text / markdown / link / actionCard
支持：@所有人、@指定手机号、交互式输入、读文件、超长自动切分、失败重试

常用命令：
  python dingtalk_bot.py --list                      # 查看所有已配置的机器人
  python dingtalk_bot.py                             # 交互式：选类型 → 输内容 → 群发所有启用的群
  python dingtalk_bot.py "内容"                       # 群发到所有 enabled 的群
  python dingtalk_bot.py "内容" --robot 主群          # 只发某个群（可逗号分隔多个）
  python dingtalk_bot.py "内容" --at-all             # @所有人
  python dingtalk_bot.py "### 标题\n正文" -t markdown --title "通知"
  python dingtalk_bot.py -f notice.txt -t markdown --title "通知"
  python dingtalk_bot.py "内容" --dry-run            # 只预览不发送
  python dingtalk_bot.py --init                      # 生成一份配置模板
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# 打包成 --windowed exe 时 stdout/stderr 是 None，先兜底
for _stream_name in ("stdout", "stderr"):
    if getattr(sys, _stream_name) is None:
        setattr(sys, _stream_name, open(os.devnull, "w", encoding="utf-8"))

def _app_dir() -> str:
    """源码运行时用脚本目录；打包成 exe 后用 exe 所在目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


SCRIPT_DIR = _app_dir()
DEFAULT_CONFIG = os.path.join(SCRIPT_DIR, "robots.json")
BASE_URL = "https://oapi.dingtalk.com/robot/send"

# 配置项默认值（robots.json 的 defaults 可覆盖）
DEFAULT_SETTINGS = {
    "timeout": 10,          # 单次请求超时（秒）
    "max_retry": 3,         # 失败重试次数
    "retry_delay": 2.0,     # 重试间隔（秒）
    "send_interval": 3.0,   # 多条消息间隔（秒），钉钉限制每分钟 20 条
    "max_text_len": 3500,   # 单条文本最大字符数，超出自动切分
}

ERR_HINTS = {
    300001: "token 无效，请检查 access_token",
    310000: "签名校验失败：请检查 SECRET 是否正确（SEC 原样使用，别去掉前缀），或本机时间是否准确",
    400101: "缺少 access_token 参数",
    430001: "消息内容为空",
    430002: "消息内容过长",
    430003: "消息内容含敏感词，已被钉钉拦截",
    130101: "发送过于频繁，请降低频率",
}

CONFIG_TEMPLATE = {
    "_说明": "钉钉机器人配置。改完保存即可，无需改代码。enabled=false 表示暂停该群。",
    "defaults": DEFAULT_SETTINGS,
    "robots": [
        {
            "name": "我的群",
            "desc": "填好 access_token 和 secret 后，把 enabled 改成 true",
            "enabled": False,
            "access_token": "填 access_token",
            "secret": "填 SEC 开头的加签密钥，不用加签就留空",
            "at_all": False,
            "at_mobiles": [],
        }
    ],
}


class ConfigError(Exception):
    pass


def init_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


# ============================ 配置加载 ============================
def load_config(path: str) -> tuple[dict, list[dict]]:
    """读取并校验 JSON 配置，返回 (settings, robots)。"""
    if not os.path.isfile(path):
        raise ConfigError(
            f"找不到配置文件：{path}\n"
            f"提示：先运行  python {os.path.basename(__file__)} --init  生成模板"
        )

    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
    except json.JSONDecodeError as e:
        raise ConfigError(
            f"配置文件不是合法 JSON：{path}\n"
            f"  第 {e.lineno} 行第 {e.colno} 列：{e.msg}\n"
            f"  常见原因：多了逗号、少了引号、用了中文引号、写了 // 注释"
        ) from e

    # 允许顶层直接是数组（只配机器人列表）
    if isinstance(raw, list):
        raw = {"robots": raw}
    if not isinstance(raw, dict):
        raise ConfigError("配置文件顶层必须是对象 {...} 或数组 [...]")

    settings = dict(DEFAULT_SETTINGS)
    user_defaults = raw.get("defaults") or {}
    if isinstance(user_defaults, dict):
        for k, v in user_defaults.items():
            if k in settings and isinstance(v, (int, float)) and not isinstance(v, bool):
                settings[k] = v

    robots_raw = raw.get("robots")
    if not isinstance(robots_raw, list) or not robots_raw:
        raise ConfigError('配置里 robots 必须是非空数组，例如："robots": [ { "name": "主群", ... } ]')

    robots = []
    seen = set()
    for i, item in enumerate(robots_raw):
        robots.append(_normalize_robot(item, i, seen))
    return settings, robots


def _normalize_robot(raw, idx: int, seen: set) -> dict:
    if not isinstance(raw, dict):
        raise ConfigError(f"robots[{idx}] 必须是对象 {{...}}")

    name = str(raw.get("name") or f"未命名群{idx + 1}").strip()
    if name in seen:
        raise ConfigError(f"机器人名称重复：{name}（名称必须唯一，--robot 靠它定位）")
    seen.add(name)

    enabled = bool(raw.get("enabled", True))

    token = str(raw.get("access_token") or "").strip()
    if not token:
        raise ConfigError(f"机器人「{name}」缺少 access_token")

    secret = str(raw.get("secret") or "").strip()

    # 占位符 / 格式检查只对启用的群做，停用的示例条目允许留占位符
    if enabled:
        if " " in token or token.startswith("填") or token.startswith("在这里"):
            raise ConfigError(f"机器人「{name}」的 access_token 还是占位符，请填真实值")
        if secret and not secret.startswith("SEC"):
            print(f"  ! 机器人「{name}」的 secret 不是 SEC 开头，钉钉加签密钥通常是 SECxxxx，请确认")

    at_mobiles = raw.get("at_mobiles") or []
    if isinstance(at_mobiles, str):
        at_mobiles = [m.strip() for m in at_mobiles.replace("，", ",").split(",") if m.strip()]
    elif isinstance(at_mobiles, list):
        at_mobiles = [str(m).strip() for m in at_mobiles if str(m).strip()]
    else:
        at_mobiles = []

    return {
        "name": name,
        "desc": str(raw.get("desc") or "").strip(),
        "enabled": bool(raw.get("enabled", True)),
        "access_token": token,
        "secret": secret or None,
        "at_all": bool(raw.get("at_all", False)),
        "at_mobiles": at_mobiles,
    }


def write_template(path: str) -> None:
    if os.path.exists(path):
        print(f"x 文件已存在，未覆盖：{path}")
        return
    with open(path, "w", encoding="utf-8") as f:
        json.dump(CONFIG_TEMPLATE, f, ensure_ascii=False, indent=2)
    print(f"✓ 已生成配置模板：{path}\n  请填写 access_token / secret 后使用")


def print_robots(robots: list[dict]) -> None:
    print(f"\n共 {len(robots)} 个机器人：\n")
    print(f"  {'状态':<6}{'名称':<30}{'加签':<6}{'默认@':<10}token(前8位)")
    print("  " + "-" * 78)
    for r in robots:
        status = "启用" if r["enabled"] else "停用"
        sign = "有" if r["secret"] else "无"
        at = "所有人" if r["at_all"] else (f"{len(r['at_mobiles'])}人" if r["at_mobiles"] else "-")
        desc = f"  — {r['desc']}" if r.get("desc") else ""
        print(f"  {status:<6}{r['name']:<30}{sign:<6}{at:<10}{r['access_token'][:8]}…{desc}")
    print()


# ============================ 加签 & 请求 ============================
def make_sign(secret: str, timestamp: str) -> str:
    """钉钉加签：HMAC-SHA256(key=secret, msg="{timestamp}\\n{secret}") → Base64"""
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(
        secret.encode("utf-8"),
        string_to_sign.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).digest()
    return base64.b64encode(digest).decode("utf-8")


def build_url(token: str, secret: str | None) -> str:
    params = {"access_token": token}
    if secret:
        ts = str(round(time.time() * 1000))
        params["timestamp"] = ts
        params["sign"] = make_sign(secret, ts)
    # urlencode 会正确处理 base64 里的 + / =，避免二次编码
    return f"{BASE_URL}?{urllib.parse.urlencode(params)}"


def _post_json(url: str, payload: dict, timeout: float) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"errcode": -1, "errmsg": f"响应不是合法 JSON: {raw[:200]}"}


def send_message(payload: dict, robot: dict, settings: dict) -> tuple[bool, str]:
    """发送一条消息，带重试。返回 (是否成功, 错误描述)。"""
    last_err = ""
    retries = int(settings["max_retry"])
    for attempt in range(1, retries + 1):
        try:
            url = build_url(robot["access_token"], robot["secret"])
            result = _post_json(url, payload, float(settings["timeout"]))
            errcode = result.get("errcode", -1)
            if errcode == 0:
                return True, ""

            hint = ERR_HINTS.get(errcode, "")
            last_err = f"errcode={errcode} errmsg={result.get('errmsg')}" + (f"（{hint}）" if hint else "")
            if errcode not in (130101, -1):   # 签名错误等重试无意义
                break
        except urllib.error.HTTPError as e:
            last_err = f"HTTP {e.code}: {e.reason}"
        except urllib.error.URLError as e:
            last_err = f"网络错误: {e.reason}"
        except Exception as e:  # noqa: BLE001
            last_err = f"{type(e).__name__}: {e}"

        if attempt < retries:
            print(f"    ! 第 {attempt} 次失败（{last_err}），{settings['retry_delay']}s 后重试…")
            time.sleep(float(settings["retry_delay"]))
    return False, last_err


# ============================ 消息构造 ============================
def build_at(at_mobiles, at_all) -> dict:
    at = {"isAtAll": bool(at_all)}
    if at_mobiles:
        at["atMobiles"] = list(at_mobiles)
    return at


def make_payload(msgtype: str, opt: dict, at_mobiles, at_all) -> dict:
    content = opt.get("content", "")
    title = opt.get("title") or "通知"
    if msgtype == "markdown":
        return {"msgtype": "markdown", "markdown": {"title": title, "text": content},
                "at": build_at(at_mobiles, at_all)}
    if msgtype == "link":
        return {"msgtype": "link", "link": {"title": title, "text": content,
                                            "messageUrl": opt.get("message_url", ""),
                                            "picUrl": opt.get("pic_url", "")}}
    if msgtype == "actionCard":
        return {"msgtype": "actionCard",
                "actionCard": {"title": title, "text": content, "btnOrientation": "0",
                               "singleTitle": opt.get("btn_title") or "查看详情",
                               "singleURL": opt.get("btn_url", "")},
                "at": build_at(at_mobiles, at_all)}
    return {"msgtype": "text", "text": {"content": content},
            "at": build_at(at_mobiles, at_all)}


def split_content(text: str, limit: int) -> list[str]:
    """按行切分，尽量不把一句话截断。"""
    if len(text) <= limit:
        return [text]
    chunks, buf = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if buf:
                chunks.append(buf)
                buf = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(buf) + len(line) > limit:
            chunks.append(buf)
            buf = line
        else:
            buf += line
    if buf:
        chunks.append(buf)
    return chunks


# ============================ 交互式输入 ============================
def read_multiline(tip: str) -> str:
    print(tip)
    print("（支持多行，单独一行输入 END 结束；直接回车留空则取消）")
    lines: list[str] = []
    while True:
        try:
            line = input()
        except EOFError:
            break
        if line.strip() == "END":
            break
        lines.append(line)
    return "\n".join(lines).strip()


def interactive() -> tuple[str, dict]:
    print("=" * 58)
    print("  钉钉机器人 · 消息群发")
    print("=" * 58)
    print("  1) 文本 text        纯文字通知")
    print("  2) Markdown         支持标题/加粗/列表/链接，样式好看")
    print("  3) 链接 link        卡片式，点击跳转网页")
    print("  4) 卡片 actionCard  带一个操作按钮")
    print("=" * 58)
    choice = input("请选择消息类型 [默认 1]: ").strip() or "1"

    if choice == "2":
        title = input("消息标题（通知列表里显示）[默认: 通知]: ").strip() or "通知"
        content = read_multiline("\n请输入 Markdown 内容，例如：\n  ### 标题\n  > 引用\n  - 列表项\n")
        return "markdown", {"content": content, "title": title}

    if choice == "3":
        title = input("卡片标题: ").strip() or "通知"
        content = read_multiline("\n请输入卡片摘要文字：")
        url = input("点击跳转链接 (https://...): ").strip()
        pic = input("封面图链接（可留空）: ").strip()
        return "link", {"content": content, "title": title, "message_url": url, "pic_url": pic}

    if choice == "4":
        title = input("卡片标题: ").strip() or "通知"
        content = read_multiline("\n请输入卡片正文（支持 Markdown）：")
        btn_title = input("按钮文字 [默认: 查看详情]: ").strip() or "查看详情"
        btn_url = input("按钮跳转链接 (https://...): ").strip()
        return "actionCard", {"content": content, "title": title,
                              "btn_title": btn_title, "btn_url": btn_url}

    content = read_multiline("\n请输入要发送的内容：")
    return "text", {"content": content}


# ============================ 主流程 ============================
def main() -> int:
    init_console()

    parser = argparse.ArgumentParser(
        description="钉钉群机器人消息群发（外部 JSON 配置）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例：\n"
               "  python dingtalk_bot.py --list\n"
               "  python dingtalk_bot.py \"今晚 22:00 维护\"\n"
               "  python dingtalk_bot.py \"告警内容\" -t markdown --title \"告警\" --robot 主群\n",
    )
    parser.add_argument("content", nargs="*", help="消息内容；不填则进入交互式输入")
    parser.add_argument("-c", "--config", default=None, help=f"配置文件路径，默认 {DEFAULT_CONFIG}")
    parser.add_argument("--init", action="store_true", help="生成配置模板 robots.json")
    parser.add_argument("--list", action="store_true", help="列出配置里的所有机器人")
    parser.add_argument("-r", "--robot", action="append", default=[],
                        help="只发给指定群，可多次使用或逗号分隔（按 name 匹配）")
    parser.add_argument("-f", "--file", help="从文本文件读取内容（UTF-8/GBK 自动识别）")
    parser.add_argument("-t", "--type", default="text",
                        choices=["text", "markdown", "link", "actionCard"], help="消息类型，默认 text")
    parser.add_argument("--title", default="通知", help="markdown/link/卡片的标题")
    parser.add_argument("--url", dest="message_url", default="", help="link/卡片的跳转链接")
    parser.add_argument("--pic-url", default="", help="link 的封面图链接")
    parser.add_argument("--btn-title", default="查看详情", help="actionCard 按钮文字")
    parser.add_argument("--btn-url", dest="btn_url", default="", help="actionCard 按钮链接")
    parser.add_argument("--at", dest="at_mobiles", default="", help="要 @ 的手机号，逗号分隔（覆盖配置）")
    parser.add_argument("--at-all", action="store_true", help="@所有人（覆盖配置）")
    parser.add_argument("--split", dest="split", action="store_true", help="超长自动切分（默认开启）")
    parser.add_argument("--no-split", dest="split", action="store_false")
    parser.set_defaults(split=True)
    parser.add_argument("--dry-run", action="store_true", help="只打印请求，不真正发送")
    args = parser.parse_args()

    config_path = os.path.abspath(args.config) if args.config else DEFAULT_CONFIG

    if args.init:
        write_template(config_path)
        return 0

    # 1. 加载配置
    try:
        settings, robots = load_config(config_path)
    except ConfigError as e:
        print(f"x 配置错误：{e}")
        return 1

    if args.list:
        print(f"配置文件：{config_path}")
        print_robots(robots)
        return 0

    # 2. 选择目标群
    if args.robot:
        wanted = []
        for chunk in args.robot:
            wanted += [x.strip() for x in chunk.replace("，", ",").split(",") if x.strip()]
        by_name = {r["name"]: r for r in robots}
        missing = [w for w in wanted if w not in by_name]
        if missing:
            print(f"x 找不到这些群：{'、'.join(missing)}")
            print(f"  可用群名：{'、'.join(by_name)}")
            return 1
        targets = [by_name[w] for w in dict.fromkeys(wanted)]
    else:
        targets = [r for r in robots if r["enabled"]]

    if not targets:
        print("x 没有可发送的目标群（检查 robots.json 里的 enabled 是否为 true）")
        return 1

    # 3. 取内容
    if args.file:
        try:
            with open(args.file, "r", encoding="utf-8") as f:
                content = f.read().strip()
        except FileNotFoundError:
            print(f"x 找不到文件：{args.file}")
            return 1
        except UnicodeDecodeError:
            with open(args.file, "r", encoding="gbk", errors="replace") as f:
                content = f.read().strip()
        msgtype, opt = args.type, {"content": content, "title": args.title,
                                   "message_url": args.message_url, "pic_url": args.pic_url,
                                   "btn_title": args.btn_title, "btn_url": args.btn_url}
    elif args.content:
        msgtype, opt = args.type, {"content": " ".join(args.content).strip(), "title": args.title,
                                   "message_url": args.message_url, "pic_url": args.pic_url,
                                   "btn_title": args.btn_title, "btn_url": args.btn_url}
    elif not sys.stdin.isatty():
        content = sys.stdin.read().strip()          # echo "内容" | python dingtalk_bot.py
        if not content:
            print("x 没有读取到任何内容")
            return 1
        msgtype, opt = args.type, {"content": content, "title": args.title,
                                   "message_url": args.message_url, "pic_url": args.pic_url,
                                   "btn_title": args.btn_title, "btn_url": args.btn_url}
    else:
        msgtype, opt = interactive()
        if not opt.get("content"):
            print("x 内容为空，已取消")
            return 1

    # 4. 校验
    if msgtype == "link" and not opt.get("message_url"):
        print("x link 类型必须提供跳转链接（--url）")
        return 1
    if msgtype == "actionCard" and not opt.get("btn_url"):
        print("x actionCard 类型必须提供按钮链接（--btn-url）")
        return 1

    # 5. 切分
    pieces = [opt]
    if args.split and msgtype in ("text", "markdown") and len(opt["content"]) > settings["max_text_len"]:
        chunks = split_content(opt["content"], int(settings["max_text_len"]))
        pieces = [dict(opt, content=c) for c in chunks]
        print(f"i 内容较长（{len(opt['content'])} 字），切分为 {len(chunks)} 条发送")

    cli_at = [m.strip() for m in args.at_mobiles.replace("，", ",").split(",") if m.strip()]

    # 6. 逐个群发送
    print(f"\n配置文件：{config_path}")
    print(f"目标群：{'、'.join(r['name'] for r in targets)}")
    print(f"消息类型：{msgtype}，共 {len(pieces)} 条\n")

    summary = []
    for ridx, robot in enumerate(targets):
        print(f"[{robot['name']}]")
        at_mobiles = cli_at or robot["at_mobiles"]
        at_all = bool(args.at_all or robot["at_all"])

        ok_count = 0
        for idx, piece in enumerate(pieces, 1):
            payload = make_payload(msgtype, piece, at_mobiles, at_all)
            tag = f"  ({idx}/{len(pieces)})" if len(pieces) > 1 else "  "

            if args.dry_run:
                print(f"{tag} 请求地址: {build_url(robot['access_token'], robot['secret'])}")
                print(f"{tag} 请求体: {json.dumps(payload, ensure_ascii=False)}")
                ok_count += 1
                continue

            print(f"{tag}发送中…", end="", flush=True)
            ok, err = send_message(payload, robot, settings)
            if ok:
                print(" ✓ 成功")
                ok_count += 1
            else:
                print(f" x 失败：{err}")
            if idx < len(pieces):
                time.sleep(float(settings["send_interval"]))

        summary.append((robot["name"], ok_count, len(pieces)))
        if ridx < len(targets) - 1:
            time.sleep(float(settings["send_interval"]))

    # 7. 汇总
    print("\n" + "=" * 46)
    print("  发送结果")
    print("=" * 46)
    for name, ok, total in summary:
        mark = "✓" if ok == total else "x"
        print(f"  {mark} {name:<26}{ok}/{total}")
    all_ok = all(ok == total for _, ok, total in summary)
    print("=" * 46)

    if args.dry_run:
        print("(dry-run) 未实际发送")
        return 0

    return 0 if all_ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已取消")
        sys.exit(130)
