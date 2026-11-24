#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回测找人通讯录准不准。

方法：从我的历史群消息里挑出真实提问（有问号/求助词），
再看「当时 30 分钟内实际接话的人」有没有落在推荐名单的 Top-N 里。
两种口径：

  ① 乐观口径 —— 这句话命中的所有分类里，取最好的那个排名
  ② 产品口径 —— 先按问题正文定一个分类（和页面搜索同一套打分），
                再看那个分类里排第几。这才是你打开页面会看到的

这个脚本只读轻推库 + contacts_index.json，不写任何东西。

用法：
    /usr/local/bin/python3 contacts_backtest.py [--days 120]
"""
import argparse
import collections
import datetime
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from contacts_build import (  # noqa: E402
    CATEGORIES, ME, QT_BASE, cat_hits, _msg_tables, load_names, norm_name, kw_hit,
)

INDEX_FILE = os.path.join(HERE, "contacts", "contacts_index.json")
QUESTION_HINT = ("？", "?", "帮", "看下", "看一下", "确认", "什么", "怎么", "为啥",
                 "为什么", "请教", "能否", "是不是", "有没有", "麻烦", "辛苦", "咋")
REPLY_WINDOW_MS = 30 * 60 * 1000


def cat_score(text, cat):
    """和 backend/server.py 的 _contacts_score 同一套算法（改一处要两边同步）。"""
    q = (text or "").lower()
    s = 0.0
    for w in cat.get("words", []):
        if kw_hit(q, w):
            s += 3.0 + min(len(w), 6) * 0.5
    for g in cat.get("groups", []):
        if g.lower() in q:
            s += 5.0 + min(len(g), 6) * 0.5
    return s


def build_cases(days=120):
    """从历史消息里造回测样本：我提问 → 30 分钟内第一个别人接话。"""
    p = os.path.join(QT_BASE, "csp4.db")
    con = sqlite3.connect("file:%s?mode=ro" % p, uri=True)
    gnames = {r[0]: (r[1] or "") for r in con.execute("select id, name from channel_detail")}
    mychans = {r[0] for r in con.execute(
        "select distinct channel_id from channel_member where account_id=?", (ME,))}
    chan_cats = {}
    for cid, nm in gnames.items():
        h = {c["id"] for c in CATEGORIES if any(g in nm for g in c["groups"])}
        if h:
            chan_cats[cid] = h
    since = int((datetime.datetime.now() - datetime.timedelta(days=days)).timestamp() * 1000)
    msgs = {}
    for t in _msg_tables(con):
        for mid, cid, frm, ts, cs in con.execute(
                'select msg_id, chat_id, "from", create_time, content_search '
                'from %s where chat_type=? and create_time>?' % t, ("channel", since)):
            if cid in mychans and mid not in msgs and cs:
                msgs[mid] = (cid, frm, ts, cs)
    con.close()
    per_chat = collections.defaultdict(list)
    for cid, frm, ts, cs in msgs.values():
        per_chat[cid].append((ts, frm, cs))
    for v in per_chat.values():
        v.sort()

    cases = []
    for cid, arr in per_chat.items():
        for i, (ts, frm, text) in enumerate(arr):
            if frm != ME or not text or len(text) < 4:
                continue
            if not any(h in text for h in QUESTION_HINT):
                continue
            cats = set(chan_cats.get(cid, ()))
            for c in CATEGORIES:
                if c["id"] not in cats and cat_hits(text, c):
                    cats.add(c["id"])
            answerer = None
            for j in range(i + 1, min(i + 20, len(arr))):
                ts2, frm2, _t2 = arr[j]
                if ts2 - ts > REPLY_WINDOW_MS:
                    break
                if frm2 != ME:
                    answerer = frm2
                    break
            if not answerer:
                continue
            cases.append({"text": text, "cats": cats, "answerer": answerer, "chat": cid})
    return cases


def evaluate_doc(cases, doc):
    """用一份通讯录（内存里的 doc）评这批样本。"""
    rank = {}
    for c in doc["categories"]:
        rank[c["id"]] = {p["account_id"]: i + 1 for i, p in enumerate(c["people"])}
    cats_by_id = {c["id"]: c for c in CATEGORIES}
    stat = collections.Counter()
    for case in cases:
        ans = case["answerer"]
        best = min((rank.get(k, {}).get(ans, 99999) for k in case["cats"]), default=99999)
        stat["cases"] += 1
        if best == 1:
            stat["o1"] += 1
        if best <= 3:
            stat["o3"] += 1
        if best <= 5:
            stat["o5"] += 1
        if best == 99999:
            stat["miss"] += 1
        scored = [(cat_score(case["text"], c), c["id"]) for c in doc["categories"]]
        scored = [x for x in scored if x[0] > 0]
        if not scored:
            stat["no_cat"] += 1
            continue
        scored.sort(reverse=True)
        pr = rank.get(scored[0][1], {}).get(ans, 99999)
        stat["p_cases"] += 1
        if pr == 1:
            stat["p1"] += 1
        if pr <= 3:
            stat["p3"] += 1
        if pr <= 5:
            stat["p5"] += 1
    n = stat["cases"] or 1
    m = stat["p_cases"] or 1
    return {"n": stat["cases"], "no_cat": stat["no_cat"],
            "o1": stat["o1"] * 100.0 / n, "o3": stat["o3"] * 100.0 / n,
            "o5": stat["o5"] * 100.0 / n, "miss": stat["miss"] * 100.0 / n,
            "p1": stat["p1"] * 100.0 / m, "p3": stat["p3"] * 100.0 / m,
            "p5": stat["p5"] * 100.0 / m}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=120)
    a = ap.parse_args()
    doc = json.loads(open(INDEX_FILE, encoding="utf-8").read())
    names = load_names()
    cases = build_cases(days=a.days)
    m = evaluate_doc(cases, doc)

    # 把结果落盘，页面底部会显示「上次回测」——让人知道这页能信到什么程度
    try:
        out = os.path.join(HERE, "contacts", "contacts_backtest.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                       "days": a.days, "cases": m["n"], "no_cat": m["no_cat"],
                       "o1": round(m["o1"], 1), "o3": round(m["o3"], 1), "o5": round(m["o5"], 1),
                       "p1": round(m["p1"], 1), "p3": round(m["p3"], 1), "p5": round(m["p5"], 1),
                       "miss": round(m["miss"], 1)}, f, ensure_ascii=False, indent=1)
    except Exception as exc:
        print("（回测结果没写成文件：%s）" % exc)

    print("回测窗口：最近 %d 天 · 有明确接话人的提问 %d 条（另有 %d 条正文判不出分类）\n"
          % (a.days, m["n"], m["no_cat"]))
    print("① 乐观口径（这句话命中的所有分类里，取最好的排名）")
    for k, label in (("o1", "Top-1"), ("o3", "Top-3"), ("o5", "Top-5")):
        print("  %-7s %.1f%%" % (label, m[k]))
    print("  %-7s %.1f%%  ← 当时接话的人不在这类的候选里" % ("未覆盖", m["miss"]))
    print("\n② 产品口径（先按问题定分类，再看那一类里排第几）— 你打开页面看到的就是这个")
    for k, label in (("p1", "Top-1"), ("p3", "Top-3"), ("p5", "Top-5")):
        print("  %-7s %.1f%%" % (label, m[k]))

    # 举例
    rank = {c["id"]: {p["account_id"]: i + 1 for i, p in enumerate(c["people"])}
            for c in doc["categories"]}
    print("\n产品口径命中/落空的例子：")
    shown = 0
    for case in cases:
        scored = sorted([(cat_score(case["text"], c), c["id"]) for c in doc["categories"]
                         if cat_score(case["text"], c) > 0], reverse=True)
        if not scored:
            continue
        pr = rank.get(scored[0][1], {}).get(case["answerer"], 99999)
        if shown >= 12:
            break
        shown += 1
        cname = next((c["name"] for c in CATEGORIES if c["id"] == scored[0][1]), "?")
        print("  [%-8s] %-40s → 实际回话的是 %s（第 %s 位）"
              % (cname, case["text"][:38].replace("\n", " "),
                 norm_name(case["answerer"], names, {})[0],
                 pr if pr != 99999 else "没进榜"))


if __name__ == "__main__":
    main()
