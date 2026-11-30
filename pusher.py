#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CampusPush —— 盯住学校网站，有新通知就推到手机。

只用标准库，Windows / Linux / 云函数都能跑。
用法：
    python pusher.py             正常跑一次：抓取、比对、推送
    python pusher.py --dry-run   只打印，不推送、不改状态
    python pusher.py --test      给已配置的渠道发一条测试消息
    python pusher.py --reset     清空「已推送」记录（下一条都会当新消息）
"""
import hashlib
import html as htmlmod
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")
STATE_PATH = os.path.join(BASE, "state.json")
LOG_PATH = os.path.join(BASE, "log.txt")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# —— 博达 CMS（川大教务处、多数学院站都是这套）的列表结构 ——
BODA_ITEM = re.compile(
    r'<a[^>]+href="(?P<href>[^"]+?\.htm)"[^>]*>\s*'
    r'<div class="date">\s*<p>\s*(?P<md>\d{1,2}/\d{1,2})\s*</p>\s*'
    r'<span>\s*(?P<year>\d{4})\s*</span>.*?'
    r'<div class="text">\s*<p>(?P<title>.*?)</p>',
    re.S | re.I)
BODA_ITEM_LOOSE = re.compile(
    r'<a[^>]+href="(?P<href>[^"]*?/info/\d+/\d+\.htm)"[^>]*>(?P<body>.*?)</a>',
    re.S | re.I)
TAG_RE = re.compile(r"<[^>]+>")


def out(msg):
    """打屏 + 追加到 log.txt，控制台编码不对也不会崩。"""
    line = "[%s] %s" % (datetime.now().strftime("%Y-%m-%d %H:%M"), msg)
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        print(line.encode("gbk", "replace").decode("gbk"), flush=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def plain(text):
    """去标签、反转义、压空白。"""
    text = TAG_RE.sub(" ", text or "")
    text = htmlmod.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def fetch(url, data=None, headers=None, timeout=25):
    hdr = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    if headers:
        hdr.update(headers)
    req = urllib.request.Request(url, data=data, headers=hdr)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def fetch_text(url, timeout=25):
    raw = fetch(url, timeout=timeout)
    for enc in ("utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def load_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError) as exc:
        out("读 %s 失败：%s（按默认处理）" % (os.path.basename(path), exc))
        return default


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


# —————————————————— 解析 ——————————————————
def parse_boda(html):
    items = []
    for m in BODA_ITEM.finditer(html):
        items.append({
            "href": m.group("href").strip(),
            "date": "%s/%s" % (m.group("year"), m.group("md")),
            "title": plain(m.group("title")),
        })
    if items:
        return items

    # 结构不同的博达站：整块取文字再拆日期
    for m in BODA_ITEM_LOOSE.finditer(html):
        text = plain(m.group("body"))
        dm = re.search(r"(\d{1,2}/\d{1,2})\s*(\d{4})", text)
        if not dm:
            dm = re.search(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", text)
            if dm:
                date = "%s/%02d/%02d" % (dm.group(1), int(dm.group(2)), int(dm.group(3)))
            else:
                date = ""
        else:
            date = "%s/%s" % (dm.group(2), dm.group(1))
        title = re.sub(r"\d{1,2}/\d{1,2}\s*\d{4}", "", text)
        title = re.sub(r"^(查看详情|详情|more)\s*>?|(查看详情|详情)\s*>?$", "", title).strip()
        if len(title) < 4:
            continue
        items.append({"href": m.group("href").strip(), "date": date, "title": title})
    return items


def parse_custom(html, pattern):
    """自定义正则模式，命名组：href / title / 可选 date。"""
    rx = re.compile(pattern, re.S | re.I)
    items = []
    for m in rx.finditer(html):
        gd = m.groupdict()
        items.append({
            "href": (gd.get("href") or "").strip(),
            "title": plain(gd.get("title") or ""),
            "date": plain(gd.get("date") or ""),
        })
    return items


def detail_of(url, strip_patterns):
    """抓详情页：拿完整标题 + 正文开头当摘要。失败就返回空。"""
    try:
        page = fetch_text(url)
    except Exception as exc:  # noqa: BLE001
        out("    （详情页没抓到，用列表标题：%s）" % exc)
        return "", ""
    title = ""
    m = re.search(r"<title>(.*?)</title>", page, re.S | re.I)
    if m:
        title = plain(m.group(1))
        for pat in strip_patterns or []:
            title = re.sub(pat, "", title).strip()
    body = ""
    m = re.search(r'id="vsb_content"[^>]*>(.*?)</div>\s*</div>', page, re.S | re.I)
    if not m:
        m = re.search(r'id="vsb_content"[^>]*>(.*)', page, re.S | re.I)
    if m:
        body = plain(m.group(1))[:160]
    return title, body


# —————————————————— 推送渠道 ——————————————————
def push_wecom(webhook, title, md):
    payload = json.dumps({"msgtype": "markdown", "markdown": {"content": md}},
                         ensure_ascii=False).encode("utf-8")
    raw = fetch(webhook, data=payload,
                headers={"Content-Type": "application/json; charset=utf-8"})
    res = json.loads(raw.decode("utf-8", "replace"))
    if res.get("errcode") == 0:
        return True, "企业微信 ok"
    return False, "企业微信返回 %s" % res


def push_serverchan(key, title, desp):
    key = key.strip()
    # SCT 开头走 Turbo 端点；sctp{uid}t... 是 Server酱³，端点不一样
    m = re.match(r"^sctp(\d+)t", key, re.I)
    if m:
        url = "https://%s.push.ft07.com/send/%s.send" % (m.group(1), key)
    else:
        url = "https://sctapi.ftqq.com/%s.send" % key
    data = urllib.parse.urlencode({"title": title, "desp": desp}).encode("utf-8")
    raw = fetch(url, data=data,
                headers={"Content-Type": "application/x-www-form-urlencoded"})
    res = json.loads(raw.decode("utf-8", "replace"))
    if res.get("code") == 0:
        return True, "Server酱 ok"
    return False, "Server酱返回 %s" % res


def push_pushplus(token, title, content):
    payload = json.dumps({"token": token, "title": title, "content": content,
                          "template": "markdown"}, ensure_ascii=False).encode("utf-8")
    raw = fetch("https://www.pushplus.plus/send", data=payload,
                headers={"Content-Type": "application/json; charset=utf-8"})
    res = json.loads(raw.decode("utf-8", "replace"))
    if res.get("code") == 200:
        return True, "PushPlus ok"
    return False, "PushPlus返回 %s" % res


def push_webhook(url, title, text):
    """自定义：POST JSON {title, text}，接 ntfy / 自建服务都行。"""
    payload = json.dumps({"title": title, "text": text}, ensure_ascii=False).encode("utf-8")
    fetch(url, data=payload,
          headers={"Content-Type": "application/json; charset=utf-8"})
    return True, "自定义 webhook ok"


def effective_channels(cfg, site=None):
    """算出这个站该用哪几个渠道。

    站点写了 "channels": [...]      → 只用列出的那几个
    站点写了 "exclude_channels"     → 从全局里剔掉这几个
    两样都没写                      → 用全局 channels（老行为，一点不变）
    """
    base = cfg.get("channels", {})
    only = None
    drop = ()
    if isinstance(site, dict):
        only = site.get("channels")
        drop = site.get("exclude_channels") or ()
    picked = {}
    for name, val in base.items():
        if name.startswith("_") or not val:
            continue
        if only is not None and name not in only:
            continue
        if name in drop:
            continue
        picked[name] = val
    return picked


def deliver(cfg, title, md_plain, md_rich, site=None):
    """按配置把消息发出去；返回 (成功数, 失败数)。"""
    ch = effective_channels(cfg, site)
    ok = fail = 0
    jobs = []
    if ch.get("wecom"):
        jobs.append(("wecom", lambda: push_wecom(ch["wecom"], title, md_rich)))
    if ch.get("serverchan"):
        jobs.append(("serverchan", lambda: push_serverchan(ch["serverchan"], title, md_rich)))
    if ch.get("pushplus"):
        jobs.append(("pushplus", lambda: push_pushplus(ch["pushplus"], title, md_rich)))
    if ch.get("webhook"):
        jobs.append(("webhook", lambda: push_webhook(ch["webhook"], title, md_plain)))
    if not jobs:
        out("还没配置推送渠道（config.json 里的 channels 全是空的），这条只在本地打印。")
        return 0, 0
    for name, job in jobs:
        try:
            good, msg = job()
        except Exception as exc:  # noqa: BLE001
            body = ""
            if isinstance(exc, urllib.error.HTTPError):
                try:
                    body = " " + exc.read().decode("utf-8", "replace")[:300]
                except Exception:  # noqa: BLE001
                    pass
            good, msg = False, "%s 出错：%s%s" % (name, exc, body)
        out(("    [%s] " % ("成功" if good else "失败")) + msg)
        ok += 1 if good else 0
        fail += 0 if good else 1
    return ok, fail


# —————————————————— 主流程 ——————————————————
def build_message(site_name, items):
    lines = []
    for it in items:
        when = it.get("date") or ""
        lines.append("- %s%s\n  %s" % ("[%s] " % when if when else "", it["title"], it["url"]))
    return "\n".join(lines)


def trim_log():
    """日志超过 1 MB 就只留最后 2000 行，防止越滚越大。"""
    try:
        if os.path.getsize(LOG_PATH) > 1024 * 1024:
            with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
                tail = f.readlines()[-2000:]
            with open(LOG_PATH, "w", encoding="utf-8") as f:
                f.writelines(tail)
    except OSError:
        pass


def in_quiet_hours(spec):
    """spec 形如 ["23:00","07:30"]，支持跨零点。"""
    if not spec or len(spec) != 2:
        return False
    try:
        now = datetime.now().strftime("%H:%M")
        start, end = spec[0], spec[1]
        if start <= end:
            return start <= now < end
        return now >= start or now < end
    except (TypeError, ValueError):
        return False


def main(argv):
    trim_log()
    dry = "--dry-run" in argv or "--dryrun" in argv
    test = "--test" in argv
    reset = "--reset" in argv
    only = None
    for a in argv:
        if a.startswith("--only="):
            only = a.split("=", 1)[1]

    cfg = load_json(CONFIG_PATH, None)
    if not cfg:
        out("找不到或读不了 config.json，先照 说明.txt 填一下。")
        return 2

    # 设置通道：python pusher.py --set wecom <地址或密钥>
    if "--set" in argv:
        i = argv.index("--set")
        if i + 1 >= len(argv):
            out("用法：python pusher.py --set wecom <地址>")
            return 2
        name = argv[i + 1]
        val = argv[i + 2] if i + 2 < len(argv) else ""
        if name not in ("wecom", "serverchan", "pushplus", "webhook"):
            out("通道名只能是 wecom / serverchan / pushplus / webhook")
            return 2
        cfg.setdefault("channels", {})[name] = val
        save_json(CONFIG_PATH, cfg)
        out("已保存通道 %s（%s）" % (name, "清空" if not val else "长度 %d" % len(val)))
        return 0

    if reset and os.path.exists(STATE_PATH):
        os.remove(STATE_PATH)
        out("已清空状态：下次跑会把当前所有条目都当成新的。")
        return 0

    if test:
        ok, fail = deliver(cfg, "CampusPush 测试消息",
                           "能收到这条，说明通道通了。",
                           "### CampusPush 测试消息\n能收到这条，说明通道通了。\n")
        return 0 if fail == 0 else 1

    state = load_json(STATE_PATH, {})
    sites = cfg.get("sites", [])
    total_new = 0
    push_ok = push_fail = 0
    fetch_fail = 0

    for site in sites:
        if not site.get("enabled", True):
            continue
        name = site.get("name") or site.get("url", "未命名")
        if only and only not in name:
            continue
        sid = site.get("id") or hashlib.sha1(name.encode("utf-8")).hexdigest()[:12]
        out("==> %s" % name)
        try:
            page = fetch_text(site["url"])
        except Exception as exc:  # noqa: BLE001
            out("    抓取失败：%s" % exc)
            fetch_fail += 1
            continue

        if site.get("type") == "custom":
            items = parse_custom(page, site["pattern"])
        else:
            items = parse_boda(page)

        # 补绝对地址、过滤、去重
        keep = []
        seen_here = set()
        includes = [w for w in site.get("include", []) if w]
        excludes = [w for w in site.get("exclude", []) if w]
        for it in items:
            it["url"] = urllib.parse.urljoin(site["url"], it["href"])
            title = it["title"]
            if includes and not any(w in title for w in includes):
                continue
            if excludes and any(w in title for w in excludes):
                continue
            if it["url"] in seen_here:
                continue
            seen_here.add(it["url"])
            keep.append(it)

        if not keep:
            out("    这个页面一条都没解析出来 —— 站点改版了？把 URL 发我，我改解析规则。")
            continue

        entry = state.setdefault(sid, {"seen": [], "last": ""})
        seen = set(entry["seen"])
        if not seen:
            # 第一次跑：只建立基线，不轰炸你
            entry["seen"] = [it["url"] for it in keep][:500]
            entry["last"] = datetime.now().isoformat(timespec="seconds")
            out("    首次抓取，记下 %d 条当基线（不推送）" % len(keep))
            continue

        fresh = [it for it in keep if it["url"] not in seen]
        if not fresh:
            out("    没有新内容（页面 %d 条都在库里）" % len(keep))
            continue

        fresh.sort(key=lambda x: x.get("date") or "")

        # 这个站指定的渠道还没填 → 不推，也**不记为已读**，配好之后会自动补推
        if not effective_channels(cfg, site):
            wanted = site.get("channels")
            out("    这个站指定的渠道还没填（%s），这轮先不推"
                % ("、".join(wanted) if wanted else "全局 channels 全空"))
            continue

        # 列表标题常被截断成「...」，去详情页取全名
        if site.get("detail_title", True):
            for it in fresh[:6]:
                full, digest = detail_of(it["url"], site.get("title_strip", []))
                if full and len(full) > len(it["title"]):
                    it["title"] = full
                if digest:
                    it["digest"] = digest

        total_new += len(fresh)
        out("    发现 %d 条新通知" % len(fresh))
        for it in fresh:
            out("      · %s %s" % (it.get("date", ""), it["title"]))

        title = "%s 更新 %d 条" % (name, len(fresh))
        lines = []
        for it in fresh:
            lines.append("- %s**%s**  \n  [原文](%s)" % (
                "`%s` " % it["date"] if it.get("date") else "", it["title"], it["url"]))
        md_rich = "### %s\n> 新增 %d 条\n\n%s\n" % (name, len(fresh), "\n".join(lines))
        md_plain = "%s\n新增 %d 条\n\n%s\n" % (
            name, len(fresh),
            "\n".join("- %s %s\n  %s" % (it.get("date", ""), it["title"], it["url"])
                      for it in fresh))

        if dry:
            out("    （--dry-run：没推送）")
            print(md_rich)
            continue

        if in_quiet_hours(site.get("quiet_hours")):
            out("    夜间静默（%s ~ %s），先攒着，过了静默时段再推"
                % (site["quiet_hours"][0], site["quiet_hours"][1]))
            continue

        ok, bad = deliver(cfg, title, md_plain, md_rich, site)
        push_ok += ok
        push_fail += bad
        entry["seen"] = ([it["url"] for it in fresh] + entry["seen"])[:500]
        entry["last"] = datetime.now().isoformat(timespec="seconds")

    if not dry:
        save_json(STATE_PATH, state)

    out("完成：新内容 %d 条，推送成功 %d 次 / 失败 %d 次，抓取失败 %d 个站点"
        % (total_new, push_ok, push_fail, fetch_fail))
    if fetch_fail and not total_new:
        return 1
    return 0 if push_fail == 0 else 2


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

    ARGS = sys.argv[1:]
    if "--loop" in ARGS:
        # 常驻模式：开机后一直待着，每 N 分钟检查一次
        every = 20
        for a in ARGS:
            if a.startswith("--every="):
                try:
                    every = max(5, int(a.split("=", 1)[1]))
                except ValueError:
                    pass
        rest = [a for a in ARGS if a != "--loop" and not a.startswith("--every=")]
        out("常驻启动：每 %d 分钟检查一次（要停就在任务管理器里结束 pythonw）" % every)
        time.sleep(45)  # 等开机后的网络就绪
        while True:
            try:
                main(rest)
            except Exception as exc:  # noqa: BLE001  常驻进程不能死
                out("这一轮出错，跳过：%s" % exc)
            time.sleep(every * 60)
    sys.exit(main(ARGS))
