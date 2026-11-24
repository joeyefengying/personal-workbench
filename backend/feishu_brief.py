#!/usr/bin/env python3
"""飞书智能推送 — 聚合轻推重要消息 + 工作台数据，动态频率推送。

推送策略:
  - 紧急（有新@我未回复）: 立即推送，不受降噪限制
  - 普通（有新消息但无@我）: 最多2小时推一次
  - 早报(08:00)/晚报(21:00): 强制全量推送
  - 无新消息: 跳过

数据源:
  1. 智能待办 (todo_db.sqlite3)
  2. @我未回复 (csp4.db)
  3. 轻推新消息摘要 (csp4.db)
  4. Git 提交

用法:
  python3 feishu_brief.py              # 正常运行（智能增量）
  python3 feishu_brief.py --full       # 全量推送
  python3 feishu_brief.py --morning    # 早报模式
  python3 feishu_brief.py --evening    # 晚报模式
"""

import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

HOME = Path.home()
WORKBENCH = HOME / "Downloads/project/mine/personal-workbench/backend"
QT_DB = HOME / "Library/Application Support/Qingtui/sqlite/344548d972f44d799aeea39ae3e231ba/csp4.db"
TODO_DB = WORKBENCH / "qingtui_data" / "todo_db.sqlite3"
STATE_FILE = WORKBENCH / "qingtui_data" / "feishu_brief_state.json"
MY_ID = "344548d972f44d799aeea39ae3e231ba"

NOISE_SUPPRESS_HOURS = 2  # 普通消息降噪：最多2小时推一次

_channels_cache = None

def _load_channels():
    global _channels_cache
    if _channels_cache is not None:
        return _channels_cache
    if not QT_DB.exists():
        return {}
    try:
        c = sqlite3.connect(str(QT_DB))
        c.row_factory = sqlite3.Row
        channels = {}
        for r in c.execute("SELECT id, name FROM channel_detail").fetchall():
            channels[r["id"]] = r["name"]
        for r in c.execute("SELECT id, name FROM collaboration").fetchall():
            channels[r["id"]] = r["name"]
        c.close()
        _channels_cache = channels
        return channels
    except Exception:
        return {}

def _resolve_name(chat_id, channels=None):
    channels = channels or _load_channels()
    return channels.get(chat_id, chat_id[:8])

def _parse_body(content):
    try:
        c = json.loads(content) if content else {}
        return c.get("body", "") or ""
    except Exception:
        return content or ""

def _load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"last_push_ts": 0, "last_normal_push_ts": 0, "pushed_msg_ids": []}

def _save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    state["pushed_msg_ids"] = state["pushed_msg_ids"][-200:]
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def get_at_me_unreplied(since_ms):
    if not QT_DB.exists():
        return []
    channels = _load_channels()
    conn = sqlite3.connect(str(QT_DB))
    conn.row_factory = sqlite3.Row
    results = []
    for i in range(20):
        try:
            rows = conn.execute(
                f"SELECT msg_id, chat_id, `from`, create_time, content "
                f"FROM message_{i} WHERE create_time >= ? AND `from` != ? "
                f"ORDER BY create_time DESC",
                (since_ms, MY_ID)
            ).fetchall()
            for row in rows:
                body = _parse_body(row["content"])
                if not body or len(body) < 5:
                    continue
                if "@张浩" not in body and "@所有人" not in body and "@all" not in body.lower():
                    continue
                chat_id = row["chat_id"]
                msg_ts = row["create_time"]
                my_replied = False
                for j in range(20):
                    try:
                        my_rows = conn.execute(
                            f"SELECT count(*) as c FROM message_{j} "
                            f"WHERE chat_id = ? AND `from` = ? AND create_time > ?",
                            (chat_id, MY_ID, msg_ts)
                        ).fetchone()
                        if my_rows["c"] > 0:
                            my_replied = True
                            break
                    except:
                        continue
                if not my_replied:
                    results.append({
                        "msg_id": row["msg_id"],
                        "chat_id": chat_id,
                        "chat_name": _resolve_name(chat_id, channels),
                        "body": body[:150],
                        "ts": msg_ts,
                        "time_str": datetime.fromtimestamp(msg_ts / 1000).strftime("%H:%M"),
                    })
        except sqlite3.OperationalError:
            continue
    conn.close()
    return results[:10]


def get_top_todos(n=5, min_score=30):
    if not TODO_DB.exists():
        return []
    conn = sqlite3.connect(str(TODO_DB))
    conn.row_factory = sqlite3.Row
    todos = []
    for row in conn.execute(
        "SELECT title, chat_name, score, topic, msg_ts, body "
        "FROM todos WHERE status='pending' AND score >= ? "
        "ORDER BY score DESC LIMIT ?",
        (min_score, n)
    ).fetchall():
        d = dict(row)
        d["body"] = (d["body"] or "")[:150]
        d["time_str"] = datetime.fromtimestamp(d["msg_ts"] / 1000).strftime("%m-%d %H:%M") if d["msg_ts"] else ""
        todos.append(d)
    conn.close()
    return todos


def get_recent_summary(since_ms):
    if not QT_DB.exists():
        return {"total": 0, "by_chat": []}
    channels = _load_channels()
    conn = sqlite3.connect(str(QT_DB))
    conn.row_factory = sqlite3.Row
    by_chat = {}
    total = 0
    for i in range(20):
        try:
            rows = conn.execute(
                f"SELECT msg_id, chat_id, `from`, create_time, content "
                f"FROM message_{i} WHERE create_time >= ? ORDER BY create_time DESC",
                (since_ms,)
            ).fetchall()
            for row in rows:
                total += 1
                cid = row["chat_id"]
                cname = _resolve_name(cid, channels)
                if cid not in by_chat:
                    by_chat[cid] = {"name": cname, "count": 0, "last_ts": 0, "last_body": "", "at_me": False}
                by_chat[cid]["count"] += 1
                by_chat[cid]["last_ts"] = max(by_chat[cid]["last_ts"], row["create_time"])
                if row["create_time"] == by_chat[cid]["last_ts"]:
                    body = _parse_body(row["content"])
                    by_chat[cid]["last_body"] = body[:80]
                    if row["from"] != MY_ID and ("@张浩" in body or "@所有人" in body):
                        by_chat[cid]["at_me"] = True
        except:
            continue
    conn.close()
    chat_list = sorted(by_chat.values(), key=lambda x: x["count"], reverse=True)
    return {"total": total, "by_chat": chat_list[:8]}


def get_git_commits(since_ms, repos=None):
    if repos is None:
        repos = [
            HOME / "Downloads/project/cisdigital/low-code",
            HOME / "Downloads/project/mine/personal-workbench",
        ]
    commits = []
    since_str = datetime.fromtimestamp(since_ms / 1000).strftime("%Y-%m-%d %H:%M:%S")
    for repo in repos:
        if not (repo / ".git").exists():
            continue
        try:
            r = subprocess.run(
                ["git", "log", "--oneline", "--since", since_str, "--all", "--no-merges"],
                capture_output=True, text=True, timeout=5, cwd=str(repo)
            )
            if r.stdout.strip():
                for line in r.stdout.strip().split("\n")[:5]:
                    commits.append(f"[{repo.name}] {line}")
        except:
            continue
    return commits


def build_brief(full=False, morning=False, evening=False):
    """生成推送内容。返回 (text, has_content, is_urgent)."""
    state = _load_state()
    now_ms = int(time.time() * 1000)
    now_str = datetime.now().strftime("%H:%M")
    now_hour = datetime.now().hour

    # ── 确定推送窗口 ──
    if morning:
        since_ms = now_ms - 14 * 3600 * 1000  # 早报=昨晚8点到现在
        title = "🌅 早报"
        full = True
    elif evening:
        since_ms = now_ms - 8 * 3600 * 1000   # 晚报=今天13点到现在
        title = "🌆 晚报"
        full = True
    elif full:
        since_ms = now_ms - 24 * 3600 * 1000
        title = "📋 全量推送"
    else:
        # 增量模式：上次推送到现在
        since_ms = state.get("last_push_ts", 0) or (now_ms - 3600 * 1000)
        max_lookback = now_ms - 4 * 3600 * 1000
        if since_ms < max_lookback:
            since_ms = max_lookback
        title = "⏰ 整点播报"

    since_str = datetime.fromtimestamp(since_ms / 1000).strftime("%H:%M")
    sections = []

    # 1. @我未回复（紧急）
    at_me = get_at_me_unreplied(since_ms)
    is_urgent = len(at_me) > 0

    if at_me:
        lines = [f"⚠️ @你未回复 ({len(at_me)})"]
        for m in at_me[:5]:
            lines.append(f"• {m['time_str']} [{m['chat_name']}] {m['body']}")
        if len(at_me) > 5:
            lines.append(f"  ...还有 {len(at_me) - 5} 条")
        sections.append("\n".join(lines))

    # 2. 智能待办 Top 5
    todos = get_top_todos(n=5, min_score=30)
    if todos:
        lines = [f"📌 待办 Top {len(todos)}"]
        for i, t in enumerate(todos, 1):
            lines.append(f"{i}. [{t['score']:.0f}分] {t['title'][:80]} — {t['chat_name']} {t['time_str']}")
        sections.append("\n".join(lines))

    # 3. 最近消息摘要
    summary = get_recent_summary(since_ms)
    if summary["total"] > 0:
        lines = [f"💬 轻推消息 ({summary['total']}条 since {since_str})"]
        for chat in summary["by_chat"][:5]:
            badge = " 🔴" if chat["at_me"] else ""
            lines.append(f"• [{chat['name']}] {chat['count']}条{badge}  最新: {chat['last_body']}")
        sections.append("\n".join(lines))

    # 4. Git 提交
    commits = get_git_commits(since_ms)
    if commits:
        lines = [f"🔧 Git 提交 ({len(commits)})"]
        for c in commits[:5]:
            lines.append(f"• {c}")
        sections.append("\n".join(lines))

    if not sections:
        return "", False, False

    header = f"{title} | {now_str}"
    body = "\n\n".join(sections)
    return f"{header}\n\n{body}", True, is_urgent


def main():
    full = "--full" in sys.argv
    morning = "--morning" in sys.argv
    evening = "--evening" in sys.argv
    force = "--force" in sys.argv

    # ── 自动检测时间模式 ──
    hour = datetime.now().hour
    if not morning and not evening and not full:
        if hour == 8:
            morning = True
        elif hour == 22:
            evening = True

    state = _load_state()
    now_ms = int(time.time() * 1000)

    text, has_content, is_urgent = build_brief(full=full, morning=morning, evening=evening)

    if not has_content:
        print("（无新消息，跳过推送）")
        return

    # ── 降噪逻辑 ──
    if not is_urgent and not morning and not evening and not full and not force:
        last_normal = state.get("last_normal_push_ts", 0)
        if last_normal and (now_ms - last_normal) < NOISE_SUPPRESS_HOURS * 3600 * 1000:
            print(f"（降噪：距上次普通推送不足{NOISE_SUPPRESS_HOURS}h，跳过）")
            return

    # 更新 state
    state["last_push_ts"] = now_ms
    if not is_urgent:
        state["last_normal_push_ts"] = now_ms
    _save_state(state)

    print(text)


if __name__ == "__main__":
    main()



