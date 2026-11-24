#!/usr/bin/env python3
"""轻推消息智能沉淀 — 每日从 csp4.db 筛选财务系统相关消息，AI 总结归纳，输出结构化 Markdown。

输出目录: ~/Downloads/笔记/笔记/项目记录/赛迪/19. 五矿统建系统/消息沉淀/
文件命名: YYYY-MM-DD_财务系统消息沉淀.md (每日一个文件，增量追加)

每篇沉淀包含:
  1. AI 总结 — 当天财务系统相关消息的归纳提炼
  2. 原始消息 — 按群分组，保留原文 (折叠展示)
"""
import json
import os
import re
import sqlite3
import sys
import time
import datetime
import hashlib
import urllib.request
import urllib.error
from pathlib import Path

# ── 路径配置 ──
HOME = Path.home()
DB_PATH = HOME / "Library/Application Support/Qingtui/sqlite/344548d972f44d799aeea39ae3e231ba/csp4.db"
ME = "344548d972f44d799aeea39ae3e231ba"
OUTPUT_DIR = HOME / "Downloads/笔记/笔记/项目记录/赛迪/19. 五矿统建系统/消息沉淀"
STATE_FILE = HOME / "Downloads/project/mine/personal-workbench/backend/qingtui_data/sediment_state.json"

# ── DeepSeek API 配置 (复用 llm_summary.py 逻辑) ──
DSH_HARNESS = HOME / "Library/Application Support/dsh-desktop/harness"
SETTINGS_FILE = DSH_HARNESS / "settings.yaml"
CREDENTIALS_FILE = DSH_HARNESS / ".credentials.yaml"
MODEL = "DeepSeek-V4-Pro"
BASE_URL = "https://ai.ctaigw.cn/v1"
API_KEY = ""

def _load_yaml(path):
    result = {}
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return result
    current_section = None
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        stripped = line.strip()
        if ":" not in stripped:
            continue
        key, _, val = stripped.partition(":")
        key = key.strip().strip('"\'')
        val = val.strip().strip('"\'')
        if indent == 0:
            if val == "":
                current_section = key
                result.setdefault(key, {})
            else:
                result[key] = val
                current_section = None
        else:
            if current_section is not None:
                section = result.setdefault(current_section, {})
                section[key] = val
    return result

def _load_api_config():
    global MODEL, BASE_URL, API_KEY
    settings = _load_yaml(SETTINGS_FILE)
    agent_model = settings.get("agent-default-model", {})
    if isinstance(agent_model, dict) and agent_model.get("provider"):
        PROVIDER = agent_model["provider"]
        if agent_model.get("model"):
            MODEL = agent_model["model"]
    llm_pi = settings.get("llm-pi-ai", {})
    providers = llm_pi.get("providers", {})
    if isinstance(providers, dict) and PROVIDER in providers:
        p = providers[PROVIDER]
        if isinstance(p, dict) and p.get("baseURL"):
            BASE_URL = p["baseURL"]
    creds = _load_yaml(CREDENTIALS_FILE)
    refs = creds.get("refs", {})
    if isinstance(refs, dict):
        for key_name in ("DIANXIN_API_KEY", "DEEPSEEK_API_KEY"):
            if refs.get(key_name):
                API_KEY = refs[key_name]
                break
    if not API_KEY:
        API_KEY = os.environ.get("DIANXIN_API_KEY", "") or os.environ.get("DEEPSEEK_API_KEY", "")

_load_api_config()

# ── 财务系统关键词 ──
# 群名关键词: 匹配到就纳入
CHANNEL_KEYWORDS = [
    "财务", "应付", "合同", "报账", "台账", "统建", "资产", "发票", "存货",
    "成本", "资金", "总账", "核算", "会计", "票据", "影像", "预算", "税务",
    "结算", "现金流", "产研", "前端", "低开", "低代码", "高开", "lcdp",
    "幂等", "共享运营", "主数据", "流程引擎", "性能测试", "UAT", "部署",
    "环境", "发版", "需求评审", "详细设计", "安全合规", "产供销存",
]

# 消息内容关键词: 消息正文匹配到则标记为高价值
CONTENT_KEYWORDS = [
    # 模块
    "应付", "应收", "总账", "资产", "存货", "成本", "合同", "资金", "预算",
    "税务", "发票", "票据", "影像", "报账", "共享", "核算", "会计凭证",
    # 技术
    "低开", "低代码", "高开", "lcdp", "页面脚本", "组件", "原子库",
    "流程引擎", "消息中心", "文件中心", "主数据", "权限", "菜单",
    # 工程
    "部署", "发版", "封板", "环境", "UAT", "准生产", "生产",
    "缺陷", "bug", "报错", "异常", "修复", "验证", "复现", "销项",
    "性能测试", "安全合规", "幂等", "回源", "期初",
    # 管理
    "需求", "排期", "评审", "详设", "详细设计", "PRD",
    "ONES", "里程碑", "上线", "930", "830", "615",
    # 组织
    "统建", "五矿", "赛迪", "产研", "财务管控", "智慧政企",
]

# 无信息量消息过滤
NOISE_PATTERNS = [
    r'^[好的收到嗯对是ok]+$', r'^\d+$', r'^[👍👌😊😂🙏]+$', r'^图片$',
    r'^\[图片\]$', r'^\[文件\]$', r'^\[语音\]$', r'^\[视频\]$',
]

def is_noise(body):
    body = body.strip()
    if not body or len(body) < 3:
        return True
    for pat in NOISE_PATTERNS:
        if re.match(pat, body):
            return True
    return False

def has_keyword(text):
    return any(kw in text for kw in CONTENT_KEYWORDS)

# ── SQLite 读取 ──
def _conn():
    if not DB_PATH.exists():
        return None
    c = sqlite3.connect(str(DB_PATH))
    c.row_factory = sqlite3.Row
    return c

def _extract_body(content, body):
    body = (body or "").strip()
    if body:
        return body
    content = (content or "").strip()
    if not content:
        return ""
    try:
        obj = json.loads(content)
        return str(obj.get("body", ""))
    except Exception:
        return ""

def _clean_body(body):
    body = re.sub(r'<[^>]+>', '', body)
    body = re.sub(r'\[图片\]|\[文件\]|\[协作文档\]|\[语音\]|\[视频\]|\[位置\]', '', body)
    return body.strip()

_name_map_cache = None
def _get_name_map():
    global _name_map_cache
    if _name_map_cache is not None:
        return _name_map_cache
    c = _conn()
    if not c:
        _name_map_cache = {}
        return _name_map_cache
    nm = {}
    try:
        for r in c.execute('SELECT account_id, remarks FROM channel_member WHERE remarks != ""').fetchall():
            if r["account_id"] not in nm:
                nm[r["account_id"]] = r["remarks"]
        for r in c.execute("SELECT content FROM chat_message_box WHERE content LIKE '%refSenderName%'").fetchall():
            try:
                obj = json.loads(r["content"])
                msg = obj.get("msg", {})
                sid = msg.get("refSenderId", "")
                sname = msg.get("refSenderName", "")
                if sid and sname and sid not in nm:
                    nm[sid] = sname
            except Exception:
                pass
    except Exception:
        pass
    finally:
        c.close()
    _name_map_cache = nm
    return nm

def get_financial_channels():
    """返回 {chat_id: channel_name} 只含财务相关群."""
    c = _conn()
    if not c:
        return {}
    try:
        rows = c.execute(
            'SELECT id, name, "join" FROM channel_detail WHERE "join"=1 AND name != ""'
        ).fetchall()
        result = {}
        for r in rows:
            name = r["name"]
            if any(kw in name for kw in CHANNEL_KEYWORDS):
                result[r["id"]] = name
        return result
    finally:
        c.close()

def fetch_messages(date_str):
    """获取某天财务相关群的所有消息 (非仅我的)."""
    dt = datetime.datetime.strptime(date_str, "%Y-%m-%d")
    start_ms = int(dt.timestamp() * 1000)
    end_ms = start_ms + 24 * 3600 * 1000

    financial_cids = get_financial_channels()
    if not financial_cids:
        return [], {}

    c = _conn()
    if not c:
        return [], financial_cids

    msgs = []
    try:
        for i in range(60):
            try:
                rows = c.execute(
                    f'SELECT msg_id, chat_id, "from", create_time, body, content FROM message_{i} '
                    f'WHERE create_time >= ? AND create_time < ? ORDER BY create_time',
                    (start_ms, end_ms)
                ).fetchall()
                for r in rows:
                    cid = r["chat_id"]
                    if cid not in financial_cids:
                        continue
                    body = _clean_body(_extract_body(r["content"], r["body"]))
                    if not body:
                        continue
                    msgs.append({
                        "msg_id": r["msg_id"],
                        "chat_id": cid,
                        "from": r["from"],
                        "ts": int(r["create_time"]),
                        "body": body,
                        "time_str": time.strftime("%H:%M", time.localtime(r["create_time"] / 1000)),
                    })
            except Exception:
                pass
    finally:
        c.close()

    return msgs, financial_cids

def filter_messages(msgs):
    """筛选有价值的消息: 关键词匹配 + 去噪."""
    valuable = []
    for m in msgs:
        body = m["body"]
        if is_noise(body):
            continue
        if has_keyword(body):
            m["is_mine"] = (m["from"] == ME)
            m["keywords"] = [kw for kw in CONTENT_KEYWORDS if kw in body][:5]
            valuable.append(m)
    return valuable

# ── AI 总结 ──
def ai_summarize(msgs, financial_cids, date_str):
    """调用 DeepSeek API 对当天消息做总结归纳."""
    if not API_KEY:
        return _fallback_summary(msgs, financial_cids, date_str)
    if not msgs:
        return f"## {date_str} 财务系统消息沉淀\n\n当天未筛选到财务系统相关消息。\n"

    # 按群分组
    by_channel = {}
    for m in msgs:
        cname = financial_cids.get(m["chat_id"], m["chat_id"])
        if cname not in by_channel:
            by_channel[cname] = []
        by_channel[cname].append(m)

    # 构建消息上下文 (每个群最多取 50 条，避免 token 爆掉)
    nm = _get_name_map()
    context_parts = []
    total = 0
    for cname, ch_msgs in sorted(by_channel.items(), key=lambda x: -len(x[1])):
        lines = [f"### 群: {cname} ({len(ch_msgs)}条)"]
        for m in ch_msgs[:50]:
            sender = "我" if m["is_mine"] else nm.get(m["from"], m["from"][:8])
            lines.append(f"  [{m['time_str']}] {sender}: {m['body'][:300]}")
            total += 1
        context_parts.append("\n".join(lines))

    context = "\n\n".join(context_parts[:30])  # 最多30个群

    prompt = f"""你是财务系统项目的技术助手。下面是 {date_str} 当天轻推群里与"五矿集团统建财务系统"相关的消息记录。
请帮我做深度沉淀，输出以下内容:

## 今日总结
（2-4 句话概括当天财务系统相关的主要进展和关注点）

## 关键信息
（按主题分组，每个主题 1-3 条要点。主题可能包括: 需求评审/详设、缺陷修复、部署发版、性能测试、
技术架构决策、业务规则确认、跨团队协调等。每条要点要包含具体内容，不要空泛）

## 系统设计启示
（从当天消息中能学到的关于财务系统设计的知识: 比如模块划分、数据模型、业务流程、
技术选型、权限模型等。这些是帮助理解系统架构的沉淀）

## 待关注
（需要跟踪的问题、待确认的事项、风险点等）

要求:
- 用中文
- 不要逐条罗列消息，要提炼归纳
- "系统设计启示"部分是重点，帮浩哥加深对财务系统的理解
- 如果消息中有技术细节（如接口报错、配置项、数据流），适当保留

消息数据 (共 {total} 条有价值消息，来自 {len(by_channel)} 个群):
{context}
"""

    data = json.dumps({
        "model": MODEL,
        "messages": [
            {"role": "system", "content": "你是财务系统项目的技术沉淀助手，擅长从工作群消息中提炼有价值的信息和系统设计知识。"},
            {"role": "user", "content": prompt},
        ],
        "max_tokens": 4096,
        "temperature": 0.3,
    }).encode()

    req = urllib.request.Request(
        f"{BASE_URL}/chat/completions",
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {API_KEY}",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = json.loads(resp.read().decode())
            choices = body.get("choices", [])
            if choices:
                return choices[0].get("message", {}).get("content", "")
            return _fallback_summary(msgs, financial_cids, date_str)
    except Exception as e:
        return _fallback_summary(msgs, financial_cids, date_str) + f"\n\n> ⚠ AI 调用失败: {e}"

def _fallback_summary(msgs, financial_cids, date_str):
    """无 API 时的规则总结."""
    by_channel = {}
    for m in msgs:
        cname = financial_cids.get(m["chat_id"], m["chat_id"])
        if cname not in by_channel:
            by_channel[cname] = []
        by_channel[cname].append(m)

    lines = [f"## {date_str} 财务系统消息沉淀", ""]
    lines.append(f"共筛选 {len(msgs)} 条有价值消息，来自 {len(by_channel)} 个群。")
    lines.append("")

    lines.append("## 关键信息")
    for cname, ch_msgs in sorted(by_channel.items(), key=lambda x: -len(x[1]))[:15]:
        lines.append(f"### {cname} ({len(ch_msgs)}条)")
        for m in ch_msgs[:10]:
            sender = "我" if m["is_mine"] else "他人"
            lines.append(f"- [{m['time_str']}] {sender}: {m['body'][:150]}")
        if len(ch_msgs) > 10:
            lines.append(f"- ... 还有 {len(ch_msgs)-10} 条")
        lines.append("")

    return "\n".join(lines)

# ── 输出 Markdown ──
def generate_markdown(date_str, ai_summary, msgs, financial_cids):
    """生成完整 Markdown: AI 总结 + 原始消息."""
    nm = _get_name_map()

    # 按群分组
    by_channel = {}
    for m in msgs:
        cname = financial_cids.get(m["chat_id"], m["chat_id"])
        if cname not in by_channel:
            by_channel[cname] = []
        by_channel[cname].append(m)

    lines = [
        f"# 财务系统消息沉淀 — {date_str}",
        "",
        f"> 生成时间: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"> 筛选范围: {len(financial_cids)} 个财务相关群, {len(msgs)} 条有价值消息",
        "",
        "---",
        "",
        ai_summary,
        "",
        "---",
        "",
        "## 原始消息",
        "",
    ]

    for cname, ch_msgs in sorted(by_channel.items(), key=lambda x: -len(x[1])):
        lines.append(f"<details>")
        lines.append(f"<summary>📋 {cname} ({len(ch_msgs)}条)</summary>")
        lines.append("")
        for m in ch_msgs:
            sender = "我" if m["is_mine"] else nm.get(m["from"], m["from"][:8])
            kws = m.get("keywords", [])
            kw_tag = f" `{'`·`'.join(kws[:3])}`" if kws else ""
            lines.append(f"- `{m['time_str']}` **{sender}**{kw_tag}: {m['body'][:500]}")
        lines.append("")
        lines.append("</details>")
        lines.append("")

    return "\n".join(lines)

# ── 输出 JSON (结构化数据，供前端富交互) ──
def generate_json(date_str, ai_summary, msgs, financial_cids):
    """生成结构化 JSON: AI总结 + 消息列表(含群名/发送人/时间/关键词) + 统计."""
    nm = _get_name_map()

    # 按群分组统计
    by_channel = {}
    for m in msgs:
        cname = financial_cids.get(m["chat_id"], m["chat_id"])
        if cname not in by_channel:
            by_channel[cname] = {"name": cname, "count": 0, "senders": set()}
        by_channel[cname]["count"] += 1
        by_channel[cname]["senders"].add(m["from"])

    # 发送人统计
    by_sender = {}
    for m in msgs:
        sender_name = "我" if m["is_mine"] else nm.get(m["from"], m["from"][:8])
        if sender_name not in by_sender:
            by_sender[sender_name] = {"name": sender_name, "count": 0, "channels": set()}
        by_sender[sender_name]["count"] += 1
        by_sender[sender_name]["channels"].add(financial_cids.get(m["chat_id"], m["chat_id"]))

    # 关键词统计
    kw_count = {}
    for m in msgs:
        for kw in m.get("keywords", []):
            kw_count[kw] = kw_count.get(kw, 0) + 1

    # 消息列表 (保留全文)
    msg_list = []
    for m in msgs:
        cname = financial_cids.get(m["chat_id"], m["chat_id"])
        sender_name = "我" if m["is_mine"] else nm.get(m["from"], m["from"][:8])
        msg_list.append({
            "id": m["msg_id"],
            "time": m["time_str"],
            "ts": m["ts"],
            "channel": cname,
            "chat_id": m["chat_id"],
            "sender": sender_name,
            "from_id": m["from"],
            "is_mine": m["is_mine"],
            "body": m["body"],
            "keywords": m.get("keywords", []),
        })

    return {
        "date": date_str,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "stats": {
            "total_messages": len(msgs),
            "total_channels": len(by_channel),
            "total_senders": len(by_sender),
            "channels": [
                {"name": v["name"], "count": v["count"], "senders": len(v["senders"])}
                for v in sorted(by_channel.values(), key=lambda x: -x["count"])
            ],
            "senders": [
                {"name": v["name"], "count": v["count"], "channels": len(v["channels"])}
                for v in sorted(by_sender.values(), key=lambda x: -x["count"])
            ],
            "top_keywords": [
                {"keyword": k, "count": v}
                for k, v in sorted(kw_count.items(), key=lambda x: -x[1])[:20]
            ],
        },
        "ai_summary": ai_summary,
        "messages": msg_list,
    }

# ── 主流程 ──
# 回填天数：cron 每天跑时，顺带复查前 N 天。
# 原因：轻推客户端不常驻时不会把消息同步进 csp4.db，22:00 跑出来是 0 条，
# 之后客户端打开补同步，历史那天就永久漏掉了。复查时若 DB 里的有价值消息
# 多于已存文件里的条数，说明有迟到数据，重新生成。
BACKFILL_DAYS = 3


def _stored_msg_count(date_str):
    """读取已存在的 JSON 沉淀里记录的消息条数，无则返回 None。"""
    jf = OUTPUT_DIR / f"{date_str}_财务系统消息沉淀.json"
    if not jf.exists():
        return None
    try:
        return int(json.loads(jf.read_text(encoding="utf-8")).get("stats", {}).get("total_messages", 0))
    except Exception:
        return None


def run(date_str=None, force=False):
    date_str = date_str or time.strftime("%Y-%m-%d")
    print(f"[{time.strftime('%H:%M:%S')}] 开始处理 {date_str} 的轻推消息...", flush=True)

    # 1. 获取消息
    msgs, financial_cids = fetch_messages(date_str)
    print(f"  财务相关群: {len(financial_cids)}个, 当天消息: {len(msgs)}条", flush=True)

    if not msgs:
        print("  当天无消息，跳过", flush=True)
        return

    # 2. 筛选有价值消息
    valuable = filter_messages(msgs)
    print(f"  有价值消息: {len(valuable)}条 (去噪+关键词匹配)", flush=True)

    if not valuable:
        print("  无有价值消息，跳过", flush=True)
        return

    # 2.5 增量守卫：已生成过且没有新增消息则跳过，避免重复烧 AI
    stored = _stored_msg_count(date_str)
    if stored is not None and not force and len(valuable) <= stored:
        print(f"  已有沉淀({stored}条) 未少于当前({len(valuable)}条)，跳过", flush=True)
        return
    if stored is not None and len(valuable) > stored:
        print(f"  检测到迟到消息: 已存 {stored} 条 → 当前 {len(valuable)} 条，重新生成", flush=True)

    # 3. AI 总结
    print("  调用 AI 总结...", flush=True)
    ai_summary = ai_summarize(valuable, financial_cids, date_str)
    print(f"  AI 总结完成: {len(ai_summary)} 字", flush=True)

    # 4. 生成 Markdown (笔记用)
    md = generate_markdown(date_str, ai_summary, valuable, financial_cids)

    # 5. 生成 JSON (前端富交互用)
    data = generate_json(date_str, ai_summary, valuable, financial_cids)

    # 6. 写文件
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    output_file = OUTPUT_DIR / f"{date_str}_财务系统消息沉淀.md"
    output_file.write_text(md, encoding="utf-8")
    print(f"  已保存 MD: {output_file}", flush=True)

    json_file = OUTPUT_DIR / f"{date_str}_财务系统消息沉淀.json"
    json_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  已保存 JSON: {json_file}", flush=True)

    # 7. 更新状态
    state = {"last_run": date_str, "last_msg_count": len(valuable), "last_file": str(output_file)}
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"  完成! {date_str} 沉淀已生成", flush=True)

if __name__ == "__main__":
    # 用法:
    #   python3 qingtui_sediment.py                → 处理今天，并回填复查前 3 天
    #   python3 qingtui_sediment.py 2026-08-26     → 强制重新生成指定日期
    date_arg = sys.argv[1] if len(sys.argv) > 1 else None
    if date_arg:
        run(date_arg, force=True)
    else:
        run()
        for _i in range(1, BACKFILL_DAYS + 1):
            _d = (datetime.date.today() - datetime.timedelta(days=_i)).isoformat()
            run(_d)
