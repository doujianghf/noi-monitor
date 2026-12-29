#!/usr/bin/env python3
"""
NOI 官网多页面更新监控

监控页面：
  1. 陕西省新闻  https://www.noi.cn/gs/xw/sx1/
  2. 名单公示    https://www.noi.cn/hjmd/mdgs/

发现新增文章时，通过已配置的渠道推送通知。渠道通过环境变量配置，可同时启用多个：
  SERVERCHAN_KEY       Server酱（微信）sendkey
  DINGTALK_TOKEN       钉钉群机器人 access_token
  TELEGRAM_BOT_TOKEN   Telegram Bot Token
  TELEGRAM_CHAT_ID     Telegram Chat ID
  BARK_KEY             Bark 推送 key
  WEBHOOK_URL          自定义 Webhook（POST JSON）
未配置任何渠道时，仍会输出到控制台并写入 notifications.log。
"""
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://www.noi.cn"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
    )
}
TIMEOUT = 20

SOURCES = [
    {"key": "sx_news", "name": "陕西省新闻", "url": "https://www.noi.cn/gs/xw/sx1/"},
    {"key": "mdgs", "name": "名单公示", "url": "https://www.noi.cn/hjmd/mdgs/"},
]

ROOT = Path(__file__).resolve().parent
STATE_FILE = ROOT / "state.json"
LOG_FILE = ROOT / "notifications.log"

# 单次运行发现"新增"超过这个数，视为页面改版等异常，跳过推送只告警
MAX_NEW_PER_RUN = 8

# 文章链接形如 /gs/xw/sx1/2026-11-24/951294.shtml
# 分页链接形如 /gs/xw/sx1/index_2.shtml，需排除
ARTICLE_RE = re.compile(r"/(\d+)\.shtml(?:[?#]|$)")
DATE_RE = re.compile(r"(20\d{2}-\d{2}-\d{2})")


def fetch(url):
    resp = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    resp.encoding = resp.apparent_encoding or "utf-8"
    return resp.text


def parse(html, source_url):
    """从列表页提取文章：ID、标题、日期、完整链接。"""
    soup = BeautifulSoup(html, "html.parser")
    items = {}
    for a in soup.find_all("a", href=True):
        href = urljoin(source_url, a["href"])
        match = ARTICLE_RE.search(href)
        if not match:
            continue
        article_id = match.group(1)
        if article_id in items:
            continue
        title = " ".join(a.get_text(" ", strip=True).split())
        if not title:
            continue
        date_match = DATE_RE.search(href)
        if not date_match:
            continue  # 没有日期的不是文章链接（如分页）
        items[article_id] = {
            "id": article_id,
            "title": title,
            "date": date_match.group(1) if date_match else "",
            "url": href,
        }
    return list(items.values())


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            pass
    return {}


def save_state(state):
    STATE_FILE.write_text(
        json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def log(message):
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {message}"
    print(line)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def format_message(source_name, item):
    """微信正文，Server酱 desp 支持 Markdown。"""
    return (
        f"**{item['title']}**\n\n"
        f"来源：{source_name}\n"
        f"日期：{item['date'] or '未知'}\n\n"
        f"[点击查看原文]({item['url']})"
    )


def push(message, title):
    """向所有已配置的渠道推送，返回各渠道结果。"""
    results = []

    key = os.getenv("SERVERCHAN_KEY")
    if key:
        try:
            r = requests.post(
                f"https://sctapi.ftqq.com/{key}.send",
                data={"title": title, "desp": message},
                timeout=TIMEOUT,
            )
            results.append(f"Server酱:{r.status_code}")
        except Exception as exc:
            results.append(f"Server酱失败:{exc}")

    token = os.getenv("DINGTALK_TOKEN")
    if token:
        try:
            r = requests.post(
                f"https://oapi.dingtalk.com/robot/send?access_token={token}",
                json={"msgtype": "text", "text": {"content": message}},
                timeout=TIMEOUT,
            )
            results.append(f"钉钉:{r.status_code}")
        except Exception as exc:
            results.append(f"钉钉失败:{exc}")

    tg_token = os.getenv("TELEGRAM_BOT_TOKEN")
    tg_chat = os.getenv("TELEGRAM_CHAT_ID")
    if tg_token and tg_chat:
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
                json={"chat_id": tg_chat, "text": message},
                timeout=TIMEOUT,
            )
            results.append(f"Telegram:{r.status_code}")
        except Exception as exc:
            results.append(f"Telegram失败:{exc}")

    bark = os.getenv("BARK_KEY")
    if bark:
        try:
            r = requests.post(
                f"https://api.day.app/{bark}",
                json={"title": title, "body": message},
                timeout=TIMEOUT,
            )
            results.append(f"Bark:{r.status_code}")
        except Exception as exc:
            results.append(f"Bark失败:{exc}")

    webhook = os.getenv("WEBHOOK_URL")
    if webhook:
        try:
            r = requests.post(
                webhook,
                json={"title": title, "text": message, "content": message},
                timeout=TIMEOUT,
            )
            results.append(f"Webhook:{r.status_code}")
        except Exception as exc:
            results.append(f"Webhook失败:{exc}")

    return results


def main():
    state = load_state()
    new_items = []
    warnings = []

    for source in SOURCES:
        try:
            html = fetch(source["url"])
        except Exception as exc:
            warnings.append(f"{source['name']} 抓取失败：{exc}")
            continue

        items = parse(html, source["url"])
        if not items:
            warnings.append(f"{source['name']} 未解析到文章，页面结构可能已变化")
            continue

        current_ids = {item["id"] for item in items}
        raw = state.get(source["key"])

        if isinstance(raw, dict):
            known = set(raw.get("ids", []))
            latest_date = raw.get("latest_date", "")
        elif isinstance(raw, list):  # 兼容旧格式
            known = set(raw)
            latest_date = ""
        else:
            # 该来源首次运行：只建立快照，不推送历史文章
            state[source["key"]] = {
                "ids": sorted(current_ids),
                "latest_date": max((i["date"] for i in items), default=""),
            }
            log(f"{source['name']}：首次运行，已记录 {len(current_ids)} 条，后续新增会推送")
            continue

        for item in items:
            if item["id"] in known:
                continue
            # 官网列表改版时，旧文章会"回流"到第一页；日期早于上次最新日期的当历史内容跳过
            if latest_date and item["date"] and item["date"] < latest_date:
                continue
            new_items.append((source["name"], item))

        # ID 集合只增不减，避免列表变动后老文章再次出现时被重复推送
        latest = max([latest_date] + [i["date"] for i in items if i["date"]])
        state[source["key"]] = {"ids": sorted(known | current_ids), "latest_date": latest}

    # 一次冒出过多"新增"通常是官网列表改版，跳过推送避免刷屏
    if len(new_items) > MAX_NEW_PER_RUN:
        warnings.append(f"本次发现 {len(new_items)} 条新增，疑似页面改版，已跳过推送")
        new_items = []

    for source_name, item in new_items:
        message = format_message(source_name, item)
        # Server酱标题最长 32 字，且不能含换行符
        title = f"NOI新通知·{item['title']}"[:32]
        log(f"发现新增：{source_name} - {item['title']}")
        results = push(message, title)
        log("推送结果：" + (", ".join(results) if results else "未配置渠道，仅本地记录"))

    for warning in warnings:
        log("警告：" + warning)

    if not new_items and not warnings:
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 检查完成，无新增")

    save_state(state)


if __name__ == "__main__":
    main()
