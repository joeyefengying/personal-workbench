"""
三层知识索引构建器 —— 个人工作台「知识台账」页的数据源

L1 任务台账：10_AI工作产物/00_台账.json（task_archive.py 生成，不在这里重算）
L2 接口台账：10_AI工作产物/**/api-ledger.json（gen_api_ledger.py 生成，不在这里重算）
L3 知识台账：现场扫 ~/.hermes/skills/ 的 SKILL.md + references + scripts，算新鲜度

设计原则（对齐用户的「可追溯 + 可复验 + 能算过期」）：
  · 每层都给出「最后更新日」与「距今天数」→ 能回答「哪条该重跑」
  · L1/L2 是**读别人的产物**，薄封装；只有 L3 是这里真扫
  · 所有来源路径可被环境变量覆盖，方便换库/测试
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

HOME = Path.home()

ARCHIVE_ROOT = Path(os.environ.get(
    "WB_ARCHIVE_ROOT",
    str(HOME / "Downloads/我的项目/2026 年 1 月 7 日集团统建项目/10_AI工作产物"),
))
LOWCODE_ROOT = Path(os.environ.get(
    "WB_LOWCODE_ROOT",
    str(HOME / "Downloads/project/cisdigital/low-code"),
))
SKILLS_ROOT = Path(os.environ.get("WB_SKILLS_ROOT", str(HOME / ".hermes/skills")))

# 视为「该复验了」的默认阈值（天）
DEFAULT_STALE_DAYS = 90

_cache: dict = {"at": 0.0, "days": None, "data": None}
CACHE_TTL = 180


# ───────────────────────────── 小工具 ─────────────────────────────
def _mtime_meta(p: Path) -> dict:
    try:
        st = p.stat()
    except OSError:
        return {"mtime": "", "days_ago": None, "size": 0}
    mt = st.st_mtime
    return {
        "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(mt)),
        "days_ago": int((time.time() - mt) // 86400),
        "size": st.st_size,
    }


def _read_head(p: Path, limit: int = 2400) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")[:limit]
    except OSError:
        return ""


def _parse_front(text: str) -> dict:
    """只取 frontmatter 里的 name / description（够用，不引 yaml 依赖）。"""
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end < 0:
        return {}
    fm = text[3:end]
    out: dict = {}
    lines = fm.split("\n")
    for i, line in enumerate(lines):
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*)$", line)
        if not m:
            continue
        k, v = m.group(1), m.group(2).strip()
        if v in ("|", ">", "|-", ">-", ""):
            # 块标量：吃到缩进结束
            parts = []
            for nxt in lines[i + 1:]:
                if nxt.strip() and not nxt.startswith((" ", "\t")):
                    break
                if nxt.strip():
                    parts.append(nxt.strip())
            v = " ".join(parts)
        out[k] = v.strip("'\"")
    return out


def _triggers(desc: str) -> list[str]:
    for kw in ("触发词", "触发条件"):
        i = desc.find(kw)
        if i >= 0:
            tail = desc[i + len(kw):]
            tail = re.split(r"适用场景|覆盖|用法|用途|##", tail)[0]
            parts = re.split(r"[、，,；;]", tail.replace("：", ""))
            return [p.strip("。 .*：") for p in parts if 2 <= len(p.strip()) <= 24][:14]
    return []


# ───────────────────────────── L3 知识 ─────────────────────────────
def _scan_skill(skill_md: Path) -> dict:
    d = skill_md.parent
    text = _read_head(skill_md, 4000)
    fm = _parse_front(text)
    desc = fm.get("description", "") or ""
    desc = re.sub(r"^\s*\|?\s*", "", desc).replace("\n", " ").strip()
    files = [_mtime_meta(skill_md)]
    refs, scripts, others = 0, 0, 0
    newest = files[0]
    oldest = files[0]
    for sub, kind in (("references", "ref"), ("scripts", "script"), ("templates", "tpl"), ("assets", "asset")):
        sd = d / sub
        if not sd.is_dir():
            continue
        for f in sd.rglob("*"):
            if not f.is_file() or f.name.startswith("."):
                continue
            if "__pycache__" in f.parts or f.suffix == ".pyc":
                continue
            m = _mtime_meta(f)
            if kind == "ref":
                refs += 1
            elif kind == "script":
                scripts += 1
            else:
                others += 1
            if m["days_ago"] is not None:
                if newest["days_ago"] is None or m["days_ago"] < newest["days_ago"]:
                    newest = m
                if oldest["days_ago"] is None or m["days_ago"] > oldest["days_ago"]:
                    oldest = m
    rel = str(d).replace(str(HOME), "~")
    cat = rel.replace("~/.hermes/skills/", "").split("/")[0]
    return {
        "slug": d.name,
        "category": cat,
        "path": rel,
        "name": fm.get("name", d.name) or d.name,
        "summary": desc[:220],
        "triggers": _triggers(desc),
        "n_ref": refs,
        "n_script": scripts,
        "n_other": others,
        "last_touched": newest["mtime"],
        "last_days_ago": newest["days_ago"],
        "oldest_days_ago": oldest["days_ago"],
        "skill_size": files[0]["size"],
        "archived": ".archive" in d.parts,
    }


def scan_skills() -> list[dict]:
    if not SKILLS_ROOT.is_dir():
        return []
    out = []
    for f in SKILLS_ROOT.rglob("SKILL.md"):
        if any(p.startswith(".") for p in f.relative_to(SKILLS_ROOT).parts):
            continue
        try:
            out.append(_scan_skill(f))
        except Exception:  # 单个 skill 读失败不影响整体
            continue
    out.sort(key=lambda x: (x["last_days_ago"] if x["last_days_ago"] is not None else 9999))
    return out


# ───────────────────────────── L1 任务台账 ─────────────────────────────
def load_l1() -> dict:
    p = ARCHIVE_ROOT / "00_台账.json"
    if not p.exists():
        return {"available": False, "path": str(p), "tasks": [], "counts": {}}
    try:
        j = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        return {"available": False, "path": str(p), "error": str(e), "tasks": [], "counts": {}}
    tasks = []
    for t in j.get("tasks", []):
        tasks.append({
            "id": t.get("id", ""),
            "product": t.get("product", ""),
            "title": t.get("title", ""),
            "type": t.get("type", ""),
            "date": t.get("date", ""),
            "env": t.get("env", ""),
            "status": t.get("status", ""),
            "todo_count": t.get("todo_count", 0),
            "data_point": t.get("data_point", ""),
            "conclusion": (t.get("conclusion") or "")[:300],
            "criteria": (t.get("criteria") or "")[:200],
            "n_outputs": t.get("n_outputs", 0),
            "outputs": t.get("outputs", []),
            "rescan": t.get("rescan", ""),
            "dir": t.get("dir", ""),
        })
    by_status: dict[str, int] = {}
    by_product: dict[str, int] = {}
    by_type: dict[str, int] = {}
    for t in tasks:
        by_status[t["status"]] = by_status.get(t["status"], 0) + 1
        by_product[t["product"]] = by_product.get(t["product"], 0) + 1
        by_type[t["type"]] = by_type.get(t["type"], 0) + 1
    meta = _mtime_meta(p)
    return {
        "available": True,
        "path": str(p).replace(str(HOME), "~"),
        "counts": {
            "tasks": len(tasks),
            "by_status": by_status,
            "by_product": by_product,
            "by_type": by_type,
            "todo_total": sum(t["todo_count"] or 0 for t in tasks),
        },
        "updated": j.get("generated_at", ""),
        **meta,
        "tasks": tasks,
    }


# ───────────────────────────── L2 接口台账 ─────────────────────────────
def find_l2_files() -> list[Path]:
    hits: list[Path] = []
    if ARCHIVE_ROOT.is_dir():
        hits += list(ARCHIVE_ROOT.rglob("api-ledger.json"))
    # 仓库里的源文件也认（有时只在仓库里跑过 --check）
    src = LOWCODE_ROOT / "docs" / "api-ledger" / "api-ledger.yaml"
    if src.exists():
        hits.append(src)
    return hits


def load_l2() -> dict:
    js = [p for p in find_l2_files() if p.suffix == ".json"]
    if not js:
        return {"available": False, "rows": [], "counts": {}, "unregistered": [], "services": {}}
    p = max(js, key=lambda x: x.stat().st_mtime)
    try:
        j = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        return {"available": False, "path": str(p), "error": str(e), "rows": [], "counts": {}, "unregistered": [], "services": {}}
    rows = [{k: r.get(k, "") for k in
             ("service", "status", "method", "path", "name", "purpose", "params", "resp",
              "pitfall", "verified", "replay", "used", "src", "env", "base")}
            for r in j.get("rows", [])]
    meta = _mtime_meta(p)
    return {
        "available": True,
        "path": str(p).replace(str(HOME), "~"),
        "generated_at": j.get("generated_at", ""),
        "last_updated": j.get("last_updated", ""),
        **meta,
        "counts": j.get("counts", {}),
        "services": j.get("services", {}),
        "auth": j.get("auth", {}),
        "rows": rows,
        "unregistered": j.get("unregistered", []),
    }


# ───────────────────────────── 组装 ─────────────────────────────
def build(stale_days: int = DEFAULT_STALE_DAYS, force: bool = False) -> dict:
    if not force and _cache["data"] is not None and _cache["days"] == stale_days \
            and time.time() - _cache["at"] < CACHE_TTL:
        return _cache["data"]

    l1 = load_l1()
    l2 = load_l2()
    skills = scan_skills()

    live = [s for s in skills if not s["archived"]]
    archived = [s for s in skills if s["archived"]]

    recent = [s for s in live if s["last_days_ago"] is not None and s["last_days_ago"] <= 7]
    stale = [s for s in live if s["last_days_ago"] is not None and s["last_days_ago"] > stale_days]

    # 待复验队列
    todo: dict[str, list] = {}
    todo["接口·入参待确认"] = [
        {"path": r["path"], "name": r["name"], "service": r["service"], "src": r["src"]}
        for r in l2.get("rows", []) if r.get("status") == "已记录"
    ]
    todo["接口·已失效（别浪费时间）"] = [
        {"path": r["path"], "name": r["name"], "service": r["service"], "pitfall": r["pitfall"]}
        for r in l2.get("rows", []) if r.get("status") == "已失效"
    ]
    todo["接口·未登记候选"] = [
        {"path": c.get("path", ""), "name": f"{c.get('hits', 0)} 处命中", "service": "",
         "src": (c.get("srcs") or [""])[0]}
        for c in l2.get("unregistered", [])
    ]
    todo["任务·还有待办"] = [
        {"path": t["title"], "name": f"待办 {t['todo_count']} 条", "service": t["product"],
         "src": t["date"]}
        for t in l1.get("tasks", []) if (t.get("todo_count") or 0) > 0
    ]
    todo["知识·久未更新"] = [
        {"path": s["path"], "name": f"{s['last_days_ago']} 天未动 · {s['n_ref']} 篇 reference",
         "service": s["category"], "src": s["last_touched"]}
        for s in stale
    ]

    category_counts: dict[str, int] = {}
    for s in live:
        category_counts[s["category"]] = category_counts.get(s["category"], 0) + 1

    data = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "stale_days": stale_days,
        "stats": {
            "l1": l1.get("counts", {}),
            "l2": l2.get("counts", {}),
            "l3": {
                "skills_live": len(live),
                "skills_archived": len(archived),
                "references": sum(s["n_ref"] for s in live),
                "scripts": sum(s["n_script"] for s in live),
                "templates": sum(s["n_other"] for s in live),
                "recent_7d": len(recent),
                "stale": len(stale),
                "categories": category_counts,
            },
            "todo_total": sum(len(v) for v in todo.values()),
        },
        "l1": l1,
        "l2": l2,
        "l3": {"skills": live, "archived": archived, "recent": recent, "stale": stale},
        "todo": todo,
        "sources": {
            "archive_root": str(ARCHIVE_ROOT).replace(str(HOME), "~"),
            "l1_file": l1.get("path", ""),
            "l2_file": l2.get("path", ""),
            "skills_root": str(SKILLS_ROOT).replace(str(HOME), "~"),
            "lowcode_root": str(LOWCODE_ROOT).replace(str(HOME), "~"),
        },
    }
    _cache.update({"at": time.time(), "days": stale_days, "data": data})
    return data


CLI_HINT = "python3 backend/knowledge_ledger.py --days 90 --out /tmp/knowledge-ledger.json"

if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=DEFAULT_STALE_DAYS)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    d = build(stale_days=a.days, force=True)
    print(f"L1 任务 {d['stats']['l1'].get('tasks', 0)} 个 ｜ L2 接口 {d['stats']['l2'].get('total', 0)} 条 ｜ "
          f"L3 skill {d['stats']['l3']['skills_live']} 个 / reference {d['stats']['l3']['references']} 篇 / "
          f"script {d['stats']['l3']['scripts']} 个 ｜ 待复验 {d['stats']['todo_total']} 项")
    for k, v in d["todo"].items():
        print(f"  · {k}: {len(v)}")
    if a.out:
        Path(a.out).write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
        print("已写出:", a.out)
