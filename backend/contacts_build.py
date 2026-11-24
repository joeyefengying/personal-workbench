#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从轻推本地库挖「问题分类 → 最该找谁」的证据，生成找人通讯录。

只读轻推 sqlite（mode=ro，绝不写）。产出 backend/contacts/contacts_index.json。
可以反复跑，跑一次多一层证据 —— 「慢慢沉淀」。

证据来源（全部是真实消息，不猜）：
  1. 我@他                  我亲自找过他（结构化 at 字段，不是文本匹配）
  2. 我@他 且他 10 分钟内回   他确实在管这事（最高质量信号）
  3. 他@我                  他主动找我
  4. 他答我                我提问后 15 分钟内他在同群接话
  5. 别人@他                第三方认定这事归他（按提问人数去重，防单人刷分）
  6. 话题发言量             他在这个话题里说了多少话
  7. 部门备注               群备注写「预算管控-张晓晶」这种，直接给强先验
  8. 共同领域群             你们在同一个领域群里（能直接找人）
  9. 时间衰减               最近一次互动越近越靠前

用法：
    /usr/local/bin/python3 contacts_build.py
    /usr/local/bin/python3 contacts_build.py --top 12
"""
import argparse
import collections
import datetime
import json
import math
import os
import re
import sqlite3

QT_BASE = os.path.expanduser(
    "~/Library/Application Support/Qingtui/sqlite/344548d972f44d799aeea39ae3e231ba"
)
ME = "344548d972f44d799aeea39ae3e231ba"
HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "contacts")
INDEX_FILE = os.path.join(OUT_DIR, "contacts_index.json")

# ---------------------------------------------------------------- 分类表
# groups = 群名关键词；words = 消息正文关键词。命中任一即算「属于这个话题」。
CATEGORIES = [
    {"id": "payable", "name": "应付报账", "emoji": "🧾",
     "groups": ["应付", "报账"],
     "words": ["应付", "报账", "付款申请", "付款单", "供应商", "三单匹配", "应付单据",
               "进共享", "暂估", "预付款", "采购单", "到票"]},
    {"id": "expense", "name": "费用报账", "emoji": "💳",
     "groups": ["费用报账", "对公费用", "费用审批"],
     "words": ["费用报账", "对公费用", "差旅", "费用申请", "报销", "费用单据", "员工费用"]},
    {"id": "shared", "name": "共享运营", "emoji": "🏢",
     "groups": ["共享运营", "共享子流程", "应付共享", "共享报账"],
     "words": ["共享运营", "共享中心", "派工", "任务池", "共享审核", "稽核", "认领",
               "退单", "共享任务"]},
    {"id": "engine", "name": "会计引擎", "emoji": "⚙️",
     "groups": ["会计引擎"],
     "words": ["会计引擎", "凭证", "记账", "分录", "入账", "借贷", "过账", "引擎规则"]},
    {"id": "masterdata", "name": "主数据", "emoji": "🗂️",
     "groups": ["主数据"],
     "words": ["主数据", "期初", "回源", "客商", "数据标准", "基准数据", "主数据同步"]},
    {"id": "ledger", "name": "总账核算", "emoji": "📒",
     "groups": ["总账", "财务核算"],
     "words": ["总账", "结账", "期末", "月结", "关账"]},
    {"id": "asset", "name": "资产管理", "emoji": "🏭",
     "groups": ["资产"],
     "words": ["资产", "资产减值", "折旧", "固定资产", "在建工程"]},
    {"id": "budget", "name": "预算管控", "emoji": "📊",
     "groups": ["预算"],
     "words": ["预算", "预算控制", "预算占用", "预算编制", "超预算"]},
    {"id": "fund", "name": "资金管理", "emoji": "💰",
     "groups": ["资金"],
     "words": ["资金", "银企", "资金计划", "付款指令", "银行账户", "现金流", "收付"]},
    {"id": "tax", "name": "税务与发票", "emoji": "🧮",
     "groups": ["税务"],
     "words": ["税务", "税率", "进项", "销项", "开票", "发票池", "计税", "税控", "发票"]},
    {"id": "contract", "name": "合同台账与往来", "emoji": "📑",
     "groups": ["合同台账", "往来报表"],
     "words": ["合同台账", "合同", "往来", "对账", "账龄"]},
    {"id": "lowcode", "name": "低开/高开平台能力", "emoji": "🧩",
     "groups": ["平台支撑", "平台使用答疑", "低开", "核心研发"],
     "words": ["低开", "低代码", "高开", "组件", "页面配置", "表单", "自定义按钮",
               "数据权限", "行权限", "菜单", "视图", "事件脚本", "help组件", "分页",
               "设计器", "建模", "弹窗", "渲染", "页面模型"]},
    {"id": "flow", "name": "流程引擎", "emoji": "🔀",
     "groups": ["流程中心", "流程开发", "流程引擎"],
     "words": ["流程", "审批流", "审批", "奥哲", "bpm", "子流程", "流程实例", "节点",
               "待办", "驳回"]},
    {"id": "frontend", "name": "前端与 UX", "emoji": "🎨",
     "groups": ["前端沟通", "UX", "UI", "移动端", "影像组件"],
     "words": ["前端", "ux", "交互", "样式", "布局", "移动端", "小程序", "影像组件",
               "视觉", "图标", "适配", "浏览器"]},
    {"id": "perf", "name": "性能与稳定性", "emoji": "⚡",
     "groups": ["性能", "APM", "18秒"],
     "words": ["性能", "卡顿", "响应时间", "apm", "听云", "压测", "并发", "首屏", "白屏"]},
    {"id": "env", "name": "环境与发布", "emoji": "🚀",
     "groups": ["环境", "发布", "上线", "值班", "域名配置", "clone"],
     "words": ["环境", "发版", "发布", "热修", "部署", "生产", "stg", "uat", "sit",
               "域名", "nginx", "回滚", "流水线", "gitlab"]},
    {"id": "security", "name": "安全合规与权限", "emoji": "🔐",
     "groups": ["安全合规", "专项检查"],
     "words": ["安全", "合规", "等保", "4a", "权限体系", "认证", "授权", "审计", "脱敏",
               "信创", "漏扫"]},
    {"id": "integration", "name": "系统集成对接", "emoji": "🔌",
     "groups": ["对接", "基础框架", "中间件", "宝兰德"],
     "words": ["对接", "接口", "api", "消息中心", "任务中心", "基础框架", "中间件",
               "宝兰德", "网关", "联调", "报文"]},
    {"id": "data", "name": "数据与报表", "emoji": "📈",
     "groups": ["代码生成", "详设"],
     "words": ["报表", "取数", "统计", "代码生成", "详设", "表结构", "导入", "导出",
               "excel", "数据源"]},
    {"id": "ai", "name": "AI 与智能化", "emoji": "🤖",
     "groups": ["AI"],
     "words": ["ai", "大模型", "智能", "agent", "提示词", "知识库", "语义", "语音"]},
]

# 权重 —— 用 contacts_tune.py 拿真实回测（205 条历史提问）扫出来的。
# 关键发现：把「话题发言量」「别人@他」压到最低、把「我问了他答/答完我追问」
# 抬到最高，产品口径 Top-3 从 26.8% 提到 41.2%。也就是：话多 ≠ 对口，
# 真跟你对过话的才是。别凭直觉往回加。
W_ASK_AT = 6.0          # 我@他（我亲自找过他）
W_REPLIED = 5.0         # 我@他之后他真的回了
W_ASKED_AT = 4.0        # 他@我
W_ANSWERED = 16.0       # 我提问后他接话（第一个接话的算满，后面的打 4 折）
W_FOLLOWUP = 14.0       # 他答完我还在追问 —— 说明确实找对人了，最强信号
W_AT_BY_OTHERS = 0.4    # 别人@他（乘 sqrt(去重提问人数)）
W_VOLUME = 0.1          # 话题发言量（乘 sqrt）—— 留着只为覆盖「没对过话但确实在管」的人
W_GROUP = 1.5           # 共同领域群基础分
W_DEPT = 20.0           # 群备注直接写着部门归属 —— 老同事手写下来的归属，比聊天量可信
FOLLOWUP_MS = 10 * 60 * 1000
VOLUME_CAP = 600
HALF_LIFE_DAYS = 90.0
ASK_REPLY_WINDOW_MS = 10 * 60 * 1000
Q_REPLY_WINDOW_MS = 15 * 60 * 1000
QUESTION_HINT = ("？", "?", "帮", "看下", "看一下", "确认", "什么", "怎么", "为啥",
                 "为什么", "请教", "能否", "是不是", "有没有", "麻烦", "辛苦")
ASCII_ONLY = re.compile(r"^[A-Za-z0-9_.\- ]+$")


def split_remark(rk):
    """群备注两种写法：「部门-姓名」和「姓名 - 部门」。返回 (姓名, 部门)。"""
    if not rk:
        return "", ""
    s = rk.strip()
    if "-" not in s and "－" not in s:
        return s, ""
    s = s.replace("－", "-")
    parts = [x.strip() for x in s.split("-") if x.strip()]
    if len(parts) < 2:
        return s, ""
    a, b = parts[0], parts[-1]
    # 哪边像人名：短 + 2-4 个汉字
    def looks_name(x):
        return bool(re.fullmatch(r"[\u4e00-\u9fa5]{2,4}", x))
    if looks_name(b) and not looks_name(a):
        return b, a
    if looks_name(a) and not looks_name(b):
        return a, b
    return (b, a) if looks_name(b) else (a, b)


def norm_name(uid, names, grem):
    """user_name 有时是拼音（hecong）或带前缀，用群备注里的中文名兜底。"""
    rec = names.get(uid, {})
    nm = (rec.get("name") or "").strip()
    dept, rkname = "", ""
    if grem:
        top_rk = grem[uid].most_common(1)[0][0] if grem[uid] else ""
        rkname, dept = split_remark(top_rk)
    if (not nm or ASCII_ONLY.match(nm)) and rkname:
        nm = rkname
    return nm or "（未知名）", dept


def _msg_tables(con):
    return [r[0] for r in con.execute(
        "select name from sqlite_master where type='table' and name glob 'message_[0-9]*' "
        "and name not like '%emoji%' and name not like '%ext%' order by name")]


def load_names():
    """account_id -> {name, desc, remark, work_number}"""
    out = {}
    for f in ("csp4.db", "6u6i.db", "q61b.db", "7wui.db"):
        p = os.path.join(QT_BASE, f)
        if not os.path.exists(p):
            continue
        con = sqlite3.connect("file:%s?mode=ro" % p, uri=True)
        try:
            for aid, nm, desc, rk, wn in con.execute(
                    "select account_id, user_name, desc, remarks, work_number from user_detail"):
                rec = out.setdefault(aid, {})
                rec.setdefault("name", nm or "")
                if desc and not rec.get("desc"):
                    rec["desc"] = desc
                if rk and not rec.get("remark"):
                    rec["remark"] = rk
                if wn and not rec.get("work_number"):
                    rec["work_number"] = wn
        except sqlite3.Error:
            pass
        try:
            for aid, nm in con.execute("select account_id, name from task_member"):
                rec = out.setdefault(aid, {})
                if nm and not rec.get("name"):
                    rec["name"] = nm
        except sqlite3.Error:
            pass
        con.close()
    return out


ASCII_WORD = re.compile(r"^[a-z0-9]+$")


def kw_hit(text_lower, w):
    """关键词命中判断。

    中文直接子串匹配；纯英文/数字词必须带词边界 —— 否则 "uat" 会在
    "situation" 里命中、"ai" 会在 "wait"/"detail" 里命中、"ui" 会在
    "guide" 里命中，把一堆不相干的消息算进分类里。
    """
    wl = (w or "").lower()
    if not wl:
        return False
    if ASCII_WORD.match(wl):
        return re.search(r"(?<![a-z0-9])" + re.escape(wl) + r"(?![a-z0-9])",
                         text_lower) is not None
    return wl in text_lower


def cat_hits(text, cat):
    t = (text or "").lower()
    for w in cat["words"]:
        if kw_hit(t, w):
            return True
    for g in cat["groups"]:
        if g in (text or ""):
            return True
    return False


def collect():
    p = os.path.join(QT_BASE, "csp4.db")
    con = sqlite3.connect("file:%s?mode=ro" % p, uri=True)
    gnames = {r[0]: (r[1] or "") for r in con.execute("select id, name from channel_detail")}
    mychans = {r[0] for r in con.execute(
        "select distinct channel_id from channel_member where account_id=?", (ME,))}
    grem = collections.defaultdict(collections.Counter)
    for aid, rk in con.execute("select account_id, remarks from channel_member "
                              "where remarks is not null and remarks != ''"):
        grem[aid][rk] += 1

    # 群 -> 命中的分类（群名判断）
    chan_cats = {}
    for cid, nm in gnames.items():
        h = {c["id"] for c in CATEGORIES if any(g in nm for g in c["groups"])}
        if h:
            chan_cats[cid] = h

    msgs = {}
    for t in _msg_tables(con):
        for mid, cid, frm, ts, cs, content in con.execute(
                'select msg_id, chat_id, "from", create_time, content_search, content '
                'from %s where chat_type=?' % t, ("channel",)):
            if cid in mychans and mid not in msgs:
                msgs[mid] = (cid, frm, ts, cs or "", content)
    con.close()

    per_chat = collections.defaultdict(list)
    for cid, frm, ts, cs, content in msgs.values():
        ats = []
        if '"at"' in content:
            try:
                m = json.loads(content).get("msg") or {}
                ats = [a.get("uid") for a in (m.get("at") or []) if a.get("uid")]
            except Exception:
                ats = []
        cats = set(chan_cats.get(cid, ()))
        if cs:
            for c in CATEGORIES:
                if c["id"] not in cats and cat_hits(cs, c):
                    cats.add(c["id"])
        per_chat[cid].append((ts, frm, cs, ats, cats))

    ask = collections.defaultdict(collections.Counter)      # 我@他
    replied = collections.defaultdict(collections.Counter)  # 我@他 他回了
    asked_me = collections.defaultdict(collections.Counter)  # 他@我
    answered = collections.defaultdict(collections.Counter)  # 他答我（第一个满分, 后面 0.4）
    followup = collections.defaultdict(collections.Counter)  # 他答完我还在追问
    at_by_others = collections.defaultdict(lambda: collections.defaultdict(set))  # 别人@他(提问人去重)
    volume = collections.defaultdict(collections.Counter)    # 话题发言量
    last = collections.defaultdict(dict)                     # 最近互动

    def touch(cat, person, ts):
        if ts and ts > last[cat].get(person, 0):
            last[cat][person] = ts

    for cid, arr in per_chat.items():
        arr.sort(key=lambda x: x[0])
        for i, (ts, frm, text, ats, cats) in enumerate(arr):
            if not cats:
                continue
            if frm == ME:
                for uid in ats:
                    if uid == ME:
                        continue
                    for c in cats:
                        ask[c][uid] += 1
                        touch(c, uid, ts)
                # 我提问（含问号/求助词/有@）
                if text and (any(h in text for h in QUESTION_HINT) or ats):
                    seen = set()
                    k = 0
                    for j in range(i + 1, min(i + 15, len(arr))):
                        ts2, frm2, _t2, _a2, _c2 = arr[j]
                        if ts2 - ts > Q_REPLY_WINDOW_MS:
                            break
                        if frm2 == ME or frm2 in seen:
                            continue
                        seen.add(frm2)
                        # 第一个接话的算满, 后面的打 4 折（老板/顺手回的人不该等权）
                        w = 1.0 if k == 0 else 0.4
                        for c in cats:
                            answered[c][frm2] += w
                            touch(c, frm2, ts2)
                        # 他答完我 10 分钟内又说话 = 在跟他继续对，说明找对人了
                        for j2 in range(j + 1, min(j + 8, len(arr))):
                            ts3, frm3, _t3, _a3, _c3 = arr[j2]
                            if ts3 - ts2 > FOLLOWUP_MS:
                                break
                            if frm3 == ME:
                                for c in cats:
                                    followup[c][frm2] += 1
                                break
                        k += 1
                        if k >= 4:
                            break
                # 我@他、他是否真的回了
                if ats:
                    for uid in ats:
                        if uid == ME:
                            continue
                        for j in range(i + 1, min(i + 15, len(arr))):
                            ts2, frm2, _t2, _a2, _c2 = arr[j]
                            if ts2 - ts > ASK_REPLY_WINDOW_MS:
                                break
                            if frm2 == uid:
                                for c in cats:
                                    replied[c][uid] += 1
                                    touch(c, uid, ts2)
                                break
            else:
                for c in cats:
                    volume[c][frm] += 1
                for uid in ats:
                    if uid == ME:
                        for c in cats:
                            asked_me[c][frm] += 1
                            touch(c, frm, ts)
                    elif uid != frm:
                        for c in cats:
                            at_by_others[c][uid].add(frm)
                            touch(c, uid, ts)

    return (gnames, mychans, grem, chan_cats, ask, replied, asked_me, answered,
            followup, at_by_others, volume, last)


def build(verbose=True, top=8, names=None, _collected=None):
    if _collected is None:
        _collected = collect()
    (gnames, mychans, grem, chan_cats, ask, replied, asked_me, answered,
     followup, at_by_others, volume, last) = _collected
    names = names or load_names()

    p = os.path.join(QT_BASE, "csp4.db")
    con = sqlite3.connect("file:%s?mode=ro" % p, uri=True)
    person_chans = collections.defaultdict(list)
    for cid, aid in con.execute("select channel_id, account_id from channel_member"):
        if cid in mychans and aid != ME:
            person_chans[aid].append(cid)
    con.close()

    now_ms = int(datetime.datetime.now().timestamp() * 1000)
    chan_hits = collections.Counter()
    for cid in mychans:
        for c in chan_cats.get(cid, ()):
            chan_hits[c] += 1

    cat_out = []
    for c in CATEGORIES:
        cid_ = c["id"]
        cands = (set(ask[cid_]) | set(replied[cid_]) | set(asked_me[cid_])
                 | set(answered[cid_]) | set(followup[cid_])
                 | set(at_by_others[cid_]) | set(volume[cid_]))
        rows = []
        for person in cands:
            a = ask[cid_].get(person, 0)
            rp = replied[cid_].get(person, 0)
            am = asked_me[cid_].get(person, 0)
            an = answered[cid_].get(person, 0)
            fu = followup[cid_].get(person, 0)
            oth = len(at_by_others[cid_].get(person, ()))
            v = volume[cid_].get(person, 0)
            if a == 0 and rp == 0 and am == 0 and an == 0 and fu == 0 and oth == 0 and v < 5:
                continue
            dept = ""
            rk = grem.get(person)
            if rk:
                _rkn, _rkd = split_remark(rk.most_common(1)[0][0])
                if _rkd and (cat_hits(_rkd, c) or cat_hits(_rkn, c)):
                    dept = _rkd
                elif cat_hits(_rkn, c):
                    dept = _rkn
            common = [gnames.get(x, x) for x in person_chans.get(person, [])]
            ts = last[cid_].get(person, 0)
            days = (now_ms - ts) / 86400000.0 if ts else 999
            decay = 0.5 ** (days / HALF_LIFE_DAYS) if ts else 0.2
            raw = (a * W_ASK_AT + rp * W_REPLIED + am * W_ASKED_AT + an * W_ANSWERED
                   + fu * W_FOLLOWUP
                   + math.sqrt(min(oth, 400)) * W_AT_BY_OTHERS
                   + math.sqrt(min(v, VOLUME_CAP)) * W_VOLUME
                   + (W_GROUP + 0.4 * min(len(common) - 1, 5) if common else 0)
                   + (W_DEPT if dept else 0))
            score = raw * (0.35 + 0.65 * decay)
            nm, _ = norm_name(person, names, grem)
            info = names.get(person, {})
            an_i = int(round(an))
            why = []
            if rp:
                why.append("我@他 %d 次、他当场回了 %d 次" % (a, rp))
            elif a:
                why.append("我@过他 %d 次" % a)
            if am:
                why.append("他@过我 %d 次" % am)
            if an_i:
                why.append("我提问后他接话 %d 次" % an_i)
            if fu:
                why.append("他答完我还在追问 %d 次" % fu)
            if oth:
                why.append("另有 %d 个人在这类问题里@他" % oth)
            if dept:
                why.append("群备注写着「%s」" % dept)
            if v >= 20:
                why.append("这个话题他发言 %d 条" % v)
            if common:
                why.append("你们同在 %d 个相关群" % len(common))
            basis = []
            if a + rp + am + an_i + fu >= 5:
                basis.append("常联系")
            if dept:
                basis.append("部门对口")
            if oth >= 10:
                basis.append("群里被@多")
            if v >= 100:
                basis.append("话题发言多")
            rows.append({
                "account_id": person,
                "name": nm,
                "dept": dept,
                "score": round(score, 1),
                "ask_at": a, "he_replied": rp, "asked_me": am, "answered": an_i,
                "followup": fu, "at_by_others": oth, "topic_msgs": v,
                "work_number": info.get("work_number") or "",
                "last_at_str": datetime.datetime.fromtimestamp(ts / 1000).strftime("%Y-%m-%d")
                if ts else "",
                "days_ago": round(days, 1) if ts else None,
                "common_groups": common[:5],
                "common_group_count": len(common),
                "basis": basis,
                "why": why,
            })
        rows.sort(key=lambda x: (-x["score"], x["name"]))
        strong = len(rows) and sum(
            1 for r in rows if r["ask_at"] + r["he_replied"] + r["asked_me"] + r["answered"] >= 3)
        level = "strong" if (chan_hits.get(cid_, 0) >= 2 and strong >= 5) else "weak"
        cat_out.append({"id": cid_, "name": c["name"], "emoji": c["emoji"],
                        "words": c["words"], "groups": c["groups"],
                        "groups_hit": chan_hits.get(cid_, 0),
                        "direct_people": strong,
                        "level": level,
                        "note": ("你有 %d 个相关群、%d 人和你真对过话，这一栏可信"
                                 % (chan_hits.get(cid_, 0), strong))
                        if level == "strong" else
                        ("你不在这类群里，只能靠别的群里提到 + 群备注推断，当参考"
                         if not chan_hits.get(cid_, 0) else
                         "相关群偏少或直接对话不多，建议核对一下"),
                        "people": rows[:60], "people_total": len(rows)})
        if verbose:
            print("\n【%s %s｜%s】相关群 %d · 直接对过话 %d 人 · 候选 %d"
                  % (c["emoji"], c["name"], level, chan_hits.get(cid_, 0), strong, len(rows)))
            for r in rows[:top]:
                print("   %-12s %7.1f  我@%-3d 他回%-3d 他@我%-3d 接话%-3d 别人@%-3d 发言%-4d %-12s %s"
                      % (r["name"], r["score"], r["ask_at"], r["he_replied"],
                         r["asked_me"], r["answered"], r["at_by_others"],
                         r["topic_msgs"], r["dept"], "/".join(r["basis"])))

    # 人索引：反过来查「这个人管什么」
    pidx = {}
    for cat in cat_out:
        for r in cat["people"]:
            rec = pidx.setdefault(r["account_id"], {
                "account_id": r["account_id"], "name": r["name"], "dept": r["dept"],
                "work_number": r["work_number"], "last_at_str": r["last_at_str"],
                "common_groups": r["common_groups"], "cats": []})
            if not rec["dept"] and r["dept"]:
                rec["dept"] = r["dept"]
            rec["cats"].append({"id": cat["id"], "name": cat["name"], "emoji": cat["emoji"],
                                "score": r["score"], "basis": r["basis"]})
    for rec in pidx.values():
        rec["cats"].sort(key=lambda x: -x["score"])
        rec["top_score"] = rec["cats"][0]["score"] if rec["cats"] else 0
    people_index = sorted(pidx.values(), key=lambda x: -x["top_score"])

    doc = {
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "轻推本地库（只读）+ user_detail 姓名表",
        "me": {"account_id": ME, "name": names.get(ME, {}).get("name", "张浩")},
        "stats": {"categories": len(cat_out), "people_known": len(names),
                  "groups_joined": len(mychans), "people_indexed": len(people_index),
                  "messages": 0},
        "weights": {"W_ASK_AT": W_ASK_AT, "W_REPLIED": W_REPLIED, "W_ASKED_AT": W_ASKED_AT,
                    "W_ANSWERED": W_ANSWERED, "W_FOLLOWUP": W_FOLLOWUP,
                    "W_AT_BY_OTHERS": W_AT_BY_OTHERS,
                    "W_VOLUME": W_VOLUME, "W_GROUP": W_GROUP, "W_DEPT": W_DEPT,
                    "HALF_LIFE_DAYS": HALF_LIFE_DAYS},
        "categories": cat_out,
        "people_index": people_index,
    }
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(INDEX_FILE, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    print("\n写出 %s（%.1f KB）" % (INDEX_FILE, os.path.getsize(INDEX_FILE) / 1024.0))
    return doc


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=8)
    a = ap.parse_args()
    build(top=a.top)
