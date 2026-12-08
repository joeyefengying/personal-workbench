#!/usr/bin/env python3
"""Personal Workbench backend - 个人项目工作台后端
聚合个人自研项目的清单 / git 状态 / 一键启动停止
"""
import http.client
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import PlainTextResponse

ROOT = Path(__file__).resolve().parent
HOME = Path.home()
CONFIG = ROOT / "apps.json"
FRONTEND_DIST = ROOT.parent / "frontend" / "dist"

# ── 统建架构文档站 (VitePress) ──────────────────────────────────────
# 源站与构建产物都在笔记目录; 工作台直接 StaticFiles 挂 /docsite, 零额外进程。
DOCSITE_ROOT = (HOME / "Downloads" / "笔记" / "笔记" / "项目记录" / "赛迪"
                / "19. 五矿统建系统" / "统建架构文档站")
DOCSITE_DIST = DOCSITE_ROOT / "docs" / ".vitepress" / "dist"
DOCSITE_URL = "/docsite/"
# 选一个真正装了 fastapi/uvicorn 的 python3, 避免 shutil.which 解析到无依赖的 /usr/bin/python3
PY_CANDIDATES = [
    "/usr/local/bin/python3",
    "/Users/zhanghao/.hermes/hermes-agent/venv/bin/python3",
    "/usr/bin/python3",
]


def _pick_python() -> str:
    """探测能 import fastapi+uvicorn 的 python3, 找不到时退回 sys.executable"""
    probe = "import fastapi, uvicorn"
    for cand in PY_CANDIDATES:
        if not os.path.exists(cand):
            continue
        try:
            r = subprocess.run([cand, "-c", probe], capture_output=True,
                               text=True, timeout=10)
            if r.returncode == 0:
                return cand
        except Exception:
            continue
    return sys.executable or "python3"


PYTHON = _pick_python()

app = FastAPI(title="Personal Workbench")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# 记录本会话启动的子进程: proj_id -> Popen
_procs = {}
_lock = threading.Lock()

def _resolve(p: str) -> Path:
    return Path(p).expanduser()

def _is_active(port: int) -> bool:
    if not port:
        return False
    try:
        s = subprocess.run(
            ["lsof", "-iTCP:%d" % port, "-sTCP:LISTEN", "-t"],
            capture_output=True, text=True, timeout=5)
        return bool(s.stdout.strip())
    except Exception:
        return False


def _http_ok(port: int, path: str = "/", timeout: float = 3.0) -> bool:
    """★ "端口在听" ≠ "能服务"。用**裸 socket** 发一个 HTTP GET 来确认。

    静态服务器进程可能活着、端口也在 LISTEN, 却对请求完全不作答(例如它的
    输出管道随父后端一起断了)。此时只用 lsof 判断就会显示"运行中", 而用户
    点开是白页 —— 正是这个误导。所以对静态站必须真发一个 HTTP 请求确认。

    ★ 为什么不用 urllib.request.urlopen:
      urlopen 走的是"全局 opener + 环境变量/系统代理"链路。macOS 的系统代理由
      SystemConfiguration 提供(_scproxy), **长跑进程里这份设置会被缓存/污染**:
      本机实测 —— 后端起 5 天后, 站点明明健康(LISTEN + curl 200 + 新进程 urlopen
      200), 后端内的 urlopen 却一路失败, 于是每次都判"未就绪", 12 秒后把好端端
      的静态服务器杀掉并报"启动失败"; 而同一时刻新建一个后端则 0.6 秒就绪。
      机器上深信服云桌面的 dvc-manageproxy 会往系统代理里注入配置, 正是污染源。
      对 127.0.0.1 的健康探测**永远不该经过代理**, 裸 socket 是这里唯一正确的做法。

    只对 static 类用: web 类(dev server)对 / 的响应不稳定, 用 HTTP 探测会
    误判成"已停止"。
    """
    if not port:
        return False
    buf = b""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(
                ("GET %s HTTP/1.0\r\nHost: 127.0.0.1:%d\r\n"
                 "User-Agent: workbench-health\r\nConnection: close\r\n\r\n"
                 % (path, port)).encode("ascii", "ignore"))
            # ★ 必须把响应读完再关闭。
            #   只读状态行就 close, 服务端还在往外写整页 index.html(17KB+),
            #   它那边会抛 BrokenPipeError 并把 traceback 打进日志 ——
            #   而这个日志正是工作台日志面板展示给用户的内容, 看上去像故障。
            while len(buf) < 524288:
                try:
                    chunk = s.recv(65536)
                except socket.timeout:
                    break          # 状态行已到手即可判活, 不必等完
                if not chunk:
                    break
                buf += chunk
    except Exception:
        return False
    if not buf.startswith(b"HTTP/"):
        return False
    try:
        code = int(buf.split(b" ", 2)[1])
    except Exception:
        return False
    return 200 <= code < 400


def _port_listener_pid(port: int) -> int:
    """拿到占用某端口(LISTEN)的 pid, 没有则 0"""
    if not port:
        return 0
    try:
        s = subprocess.run(
            ["lsof", "-iTCP:%d" % port, "-sTCP:LISTEN", "-t"],
            capture_output=True, text=True, timeout=5)
        out = s.stdout.strip().splitlines()
        return int(out[0]) if out else 0
    except Exception:
        return 0


def _is_our_site_server(pid: int) -> bool:
    """确认某 pid 是本工作台拉起的静态服务器 (只杀自己拉起来的, 不碰别人的进程)

    注意 ROOT 是 backend/ 目录本身, 别拼成 backend/backend。
    """
    if not pid:
        return False
    try:
        s = subprocess.run(["ps", "-o", "command=", "-p", str(pid)],
                           capture_output=True, text=True, timeout=5)
        cmdline = s.stdout.strip()
        return bool(cmdline) and str(SITE_SERVER) in cmdline
    except Exception:
        return False


def _site_is_stale(port: int, probes: int = 3, gap: float = 0.6,
                   timeout: float = 4.0) -> bool:
    """连续多次探不到响应才算"僵死"。

    ★ 单次探测失败绝不足以判死: 机器正忙(比如在跑全盘扫描)时, 一个健康的
    服务器也可能 3 秒内没答上来。早先按单次结果就把它杀掉, 结果把一个好好的
    文档站毙了, 而且没验证替代进程是否真的起来 —— 于是服务直接消失。
    """
    if not port:
        return False
    for _ in range(max(1, probes)):
        if _http_ok(port, timeout=timeout):
            return False
        time.sleep(gap)
    return True


def _free_stale_site_port(port: int) -> bool:
    """端口被"自己的静态服务器"占着却不作答 -> 清掉它, 让调用方重新拉起。

    三重保险: ① 连续多次探不到才算僵死 ② 只杀本工作台 site_server.py 的进程
    ③ 杀之前再确认一次, 避免误伤刚好慢了一拍的健康服务。

    返回是否做过清理。
    """
    pid = _port_listener_pid(port)
    if not pid or not _is_our_site_server(pid):
        return False
    if not _site_is_stale(port):
        return False
    if _http_ok(port, timeout=6.0):        # 最后再给一次机会
        return False
    try:
        os.kill(pid, signal.SIGTERM)
        for _ in range(24):
            time.sleep(0.25)
            if _port_listener_pid(port) == 0:
                return True
        os.kill(pid, signal.SIGKILL)
        time.sleep(0.5)
        return True
    except Exception:
        return False


def _kill_port_owner(port: int, expect_paths: list[str]) -> bool:
    """只杀"能归属到本项目"的端口占用者。

    取代早先的 `pkill -f ":<port>"` —— 那种按端口字符串全局匹配的写法会误杀
    命令行里恰好含 `:<port>` 的其他进程, 太危险。这里要求命中进程的命令行
    里出现项目路径(或本工作台的 site_server.py), 归属不上就不动。
    """
    pid = _port_listener_pid(port)
    if not pid:
        return False
    try:
        s = subprocess.run(["ps", "-o", "command=", "-p", str(pid)],
                           capture_output=True, text=True, timeout=5)
        cmdline = s.stdout.strip()
    except Exception:
        return False
    if not cmdline:
        return False
    owns = str(SITE_SERVER) in cmdline or any(
        p and p in cmdline for p in expect_paths)
    if not owns:
        return False
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except Exception:
        try:
            os.kill(pid, signal.SIGTERM)
        except Exception:
            return False
    for _ in range(20):
        time.sleep(0.25)
        if _port_listener_pid(port) == 0:
            return True
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except Exception:
        pass
    return True

def _git_info(path: Path) -> dict:
    git_dir = path / ".git"
    if not git_dir.exists():
        return {"isGit": False, "branch": "", "dirty": 0, "remote": "", "lastCommit": ""}
    try:
        def run(*a):
            r = subprocess.run(["git", "-C", str(path), *a],
                               capture_output=True, text=True, timeout=5)
            return r.stdout.strip()
        branch = run("branch", "--show-current")
        dirty = int(run("status", "--porcelain") and len(run("status", "--porcelain").splitlines()) or 0)
        remote = run("remote", "get-url", "origin").replace("https://github.com/", "").rstrip(".git")
        last = run("log", "-1", "--format=%h %s", "--date=short")
        return {"isGit": True, "branch": branch, "dirty": dirty,
                "remote": remote, "lastCommit": last}
    except Exception as e:
        return {"isGit": True, "error": str(e)}

def _expand_cmd(cmd: str, run_dir: Path, path: Path) -> str:
    return cmd.replace("{python}", PYTHON).replace("{path}", str(path))

# ---------------------------------------------------------------
# 服务模型 (项目 -> 多个可独立启动的服务)
# 一个项目往往同时有: 桌面客户端 / 后端接口 / 已构建的文档站 / 热更dev server ...
# kind 语义:
#   web    有端口, 起进程后等端口就绪 -> 可打开页面
#   app    本地应用 (Electron / open 命令), 无端口, 起进程即用
#   api    后端接口服务, 有端口, 但不自动开浏览器
#   static 已有构建产物的站点。两种挂载模式自动选择 (见 _static_mode):
#            inline -> 零进程挂 /site/<id>/  (站点 base 与挂载前缀兼容时)
#            port   -> 起内置极小静态服务器挂独立端口根路径 (base='/' 的站点,
#                      因为子路径挂载会让它的客户端路由 404)
#   cli    一次性命令 (构建 / 同步), 跑完看日志
# ---------------------------------------------------------------
SERVICE_KINDS = ("web", "app", "api", "static", "cli")
SITE_SERVER = ROOT / "site_server.py"
# 站点是否能在子路径下正常跑: 只看首屏 HTML 里有没有根绝对路径引用。
_ABS_REF_PROBE = re.compile(rb'(?:href|src)="/(?!/)')


def _static_mode(root: Path, want_port: bool) -> str:
    """决定 static 服务的挂载模式。
    返回 'port' (需要独立端口) 或 'inline' (零进程子路径挂载)。
    判据: index.html 里若有 href="/..." / src="/..."(根绝对路径) 这种引用, 说明站点
    是按 base='/' 构建的 —— 子路径挂载时它的客户端路由 base 不匹配, 站内跳转必 404,
    必须走独立端口; 否则可以在子路径下正常低开。
    """
    if want_port:
        return "port"
    idx = root / "index.html"
    if not idx.is_file():
        return "port"
    try:
        head = idx.read_bytes()[:200000]
    except Exception:
        return "port"
    return "port" if _ABS_REF_PROBE.search(head) else "inline"


def _raw_services(proj: dict) -> list:
    """把各代配置格式归一成 services 列表 (不做路径解析)。
    - 新格式: proj["services"]
    - 旧格式 A: proj["cmd"] -> 合成一条主服务
    - 旧格式 B: proj["children"] -> 每条一个服务
    """
    out = list(proj.get("services") or [])
    if not out and proj.get("cmd"):
        out.append({
            "id": proj["id"],
            "name": "主服务",
            "kind": "web" if proj.get("port") else "app",
            "desc": proj.get("desc", ""),
            "cmd": proj["cmd"],
            "port": proj.get("port", 0),
            "url": proj.get("url", ""),
            # 旧格式的 runDir 是绝对/带~路径, 用 path 键承载
            "path": proj.get("runDir") or proj.get("path", ""),
        })
    for c in (proj.get("children") or []):
        c = dict(c)
        c.setdefault("kind", "api" if c.get("api") else "web")
        out.append(c)
    return out


def _resolve_service_dir(svc: dict, proj_path: Path) -> Path:
    """服务工作目录: 绝对 path 优先 -> 相对项目根的 dir -> 项目根"""
    if svc.get("path"):
        return _resolve(svc["path"])
    d = (svc.get("dir") or "").strip("/")
    if d:
        return proj_path / d
    return proj_path


def _pid_alive(sid: str) -> bool:
    p = _procs.get(sid)
    return bool(p and p.poll() is None)


def _build_service(svc: dict, proj_path: Path) -> dict:
    run_dir = _resolve_service_dir(svc, proj_path)
    port = int(svc.get("port") or 0)
    cmd = svc.get("cmd") or ""
    kind = svc.get("kind") or ("web" if port else ("app" if cmd else "static"))
    if kind not in SERVICE_KINDS:
        kind = "web"
    s = {
        "id": svc["id"],
        "name": svc.get("name") or svc["id"],
        "kind": kind,
        "desc": svc.get("desc", ""),
        "group": svc.get("group", ""),
        "runDir": str(run_dir),
        "dirExists": run_dir.is_dir(),
        "projectPath": str(proj_path),
        "cmd": cmd,
        "port": port,
        "url": svc.get("url", "") or ("http://127.0.0.1:%d" % port if port else ""),
        # 可选: 覆盖"打开"按钮的真实地址 (如静态站产物其实挂在别处)
        "openUrl": svc.get("openUrl", ""),
        # 扫描/人工留下的警示 (如"依赖未安装"、"端口<1024需 root")
        "note": svc.get("note", ""),
        # 无端口时隐藏命令行按钮的开关 (如 docs 热更 dev server 需要有端口)
        "canStart": bool(cmd) and kind != "static",
    }
    if kind == "static":
        sd = _resolve(svc["staticDir"]) if svc.get("staticDir") else run_dir
        s["staticDir"] = str(sd)
        s["ready"] = (sd / "index.html").exists()
        has_open = bool(svc.get("openUrl"))
        mode = ("inline" if has_open
                else _static_mode(sd, bool(svc.get("forcePort")))) if s["ready"] else "inline"
        s["mountMode"] = mode
        if mode == "port":
            # 需要独立端口: 用内置极小静态服务器 (支持 cleanUrls), 命令由后端补全
            p = int(svc.get("servePort") or 0)
            s["port"] = p
            s["url"] = "http://127.0.0.1:%d/" % p if p else ""
            s["cmd"] = '{python} "%s" "%s" %d' % (SITE_SERVER, sd, p) if p else ""
            s["canStart"] = bool(p)
            s["servePort"] = p
            # ★ 用真实 HTTP 响应判活, 不用 lsof:
            #   进程活着 + 端口在听, 但对请求不作答的情况真实存在(输出管道断裂),
            #   那时 lsof 会说"运行中", 用户点开却是白页。
            listening = _is_active(p)
            healthy = _http_ok(p) if listening else False
            s["active"] = healthy
            s["health"] = "ok" if healthy else ("no-response" if listening else "down")
        else:
            # 零进程: 直接挂 /site/<id>/  (显式声明 openUrl 时以它为准)
            s["siteUrl"] = "/site/%s/" % svc["id"]
            s["active"] = s["ready"]
            s["canStart"] = False
    else:
        s["active"] = _is_active(port) if port else _pid_alive(svc["id"])
    # 统一"打开地址": 显式 openUrl > 零进程挂载点 > 服务自身 url
    s["openTarget"] = s.get("openUrl") or s.get("siteUrl") or s.get("url") or ""
    return s


def _build_project(proj: dict) -> dict:
    path = _resolve(proj.get("path", ""))
    services = [_build_service(s, path) for s in _raw_services(proj)]
    p = {
        "id": proj["id"],
        "name": proj["name"],
        "path": str(path),
        "desc": proj.get("desc", ""),
        "type": proj.get("type", "web"),
        "git": _git_info(path),
        "hasSession": proj["id"] in _load_proj_sessions(),
        "services": services,
        "serviceCount": len(services),
        "activeCount": sum(1 for s in services if s["active"]),
    }
    p["active"] = p["activeCount"] > 0
    # 卡片级快捷入口: 主服务(第一条可启动的) + 文档站(static)
    main = next((s for s in services if s.get("canStart")), None) or (services[0] if services else None)
    doc = next((s for s in services if s["kind"] == "static"), None)
    if main:
        p["cmd"] = main["cmd"]
        p["runDir"] = main["runDir"]
        p["port"] = main["port"]
        p["url"] = main["url"]
        p["active"] = main["active"]
    elif doc:
        p["url"] = doc["siteUrl"]
        p["active"] = doc["active"]
    return p

def _load_config() -> dict:
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    cats = []
    for cat in cfg["categories"]:
        cats.append({
            "key": cat["key"], "name": cat["name"], "icon": cat.get("icon", "tool"),
            "projects": [_build_project(pr) for pr in cat["projects"]],
        })
    return {"categories": cats}

# ---------------------------------------------------------------
# Skill 目录 — 递归扫描三套 skill 库（我的技能 / Hermes 自带 / Claude 技能）
# 每条给出：用途、触发词、分类、脚本数、常用命令（可一键复制 / 导出速查表）
# ---------------------------------------------------------------
SKILL_ROOTS = {
    "hermes": [Path.home() / ".hermes" / "skills"],
    "builtin": [Path.home() / ".hermes" / "hermes-agent" / "skills"],
    "claude": [Path.home() / "Downloads" / "笔记" / "笔记" / ".claude" / "skills"],
}
SKILL_SOURCE_LABEL = {"hermes": "我的技能", "builtin": "Hermes 自带", "claude": "Claude 技能"}
SKILL_CATEGORY_LABEL = {
    "(根目录)": "单文件技能",
    "autonomous-ai-agents": "Agent 自动化",
    "creator": "技能工程",
    "creative": "创意设计",
    "data": "数据与报表",
    "diagramming": "图表绘制",
    "github": "GitHub",
    "gitlab": "GitLab",
    "graphify": "知识图谱",
    "mlops": "模型运维",
    "openclaw-imports": "导入技能",
    "research": "研究检索",
    "software-development": "软件开发",
    "workflows": "工作流",
    "media": "音视频",
}
SKILL_SKIP_DIRS = {".archive", ".curator_backups", ".hub", ".git", "node_modules", "__pycache__"}
SKILL_COMMANDS_FILE = ROOT / "skill_commands.json"


def _grab_front(front: str, key: str) -> str:
    """frontmatter 取值，兼容单行 / 管道块(|) / 折叠块(>)"""
    blk = re.search(rf"^{key}:[ \t]*[|>][-+]?[ \t]*\n((?:[ \t]+\S.*\n|[ \t]*\n)+)", front, re.M)
    if blk:
        return " ".join(l.strip() for l in blk.group(1).splitlines() if l.strip())
    one = re.search(rf"^{key}:[ \t]*(.+)$", front, re.M)
    if one:
        return one.group(1).strip().strip('"').strip("'")
    return ""


def _extract_keywords(front: str, body: str) -> list:
    """抽「触发词：a、b、c」里的关键词，最多 8 个"""
    m = re.search(r"触发词[：:][ \t]*([^\n。]+)", front + "\n" + body[:1500])
    if not m:
        return []
    parts = re.split(r"[、,，/|]", m.group(1))
    return [k.strip() for k in parts if k.strip()][:8]


def _parse_skill_meta(skill_dir: Path) -> dict:
    """从 SKILL.md frontmatter 提取 name/description/version/keywords"""
    md = skill_dir / "SKILL.md"
    if not md.exists():
        return None
    try:
        text = md.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return None
    meta = {"name": skill_dir.name, "description": "", "version": "", "keywords": []}
    m = re.match(r"^---[ \t]*\n(.*?)\n---[ \t]*\n", text, re.S)
    if not m:
        return meta
    front = m.group(1)
    meta["name"] = _grab_front(front, "name") or skill_dir.name
    meta["description"] = _grab_front(front, "description")
    meta["version"] = _grab_front(front, "version")
    meta["keywords"] = _extract_keywords(front, text[m.end():])
    return meta


def _load_skill_commands() -> dict:
    """精选常用命令（手工维护，见 backend/skill_commands.json）。key = skill slug"""
    f = SKILL_COMMANDS_FILE
    if not f.exists():
        return {}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _scan_skills() -> list:
    """递归扫三套库。followlinks=True 因为 Claude 库里的 lark-* 是指向 ~/.agents 的软链"""
    out = []
    cmds = _load_skill_commands()
    seen_real = set()
    for source, roots in SKILL_ROOTS.items():
        for root in roots:
            if not root.exists():
                continue
            for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
                real = os.path.realpath(dirpath)
                if real in seen_real:          # 软链环 / 重复挂载
                    dirnames[:] = []
                    continue
                seen_real.add(real)
                dirnames[:] = [d for d in dirnames
                               if d not in SKILL_SKIP_DIRS and not d.startswith(".")]
                if "SKILL.md" not in filenames:
                    continue
                skill_dir = Path(dirpath)
                meta = _parse_skill_meta(skill_dir)
                if not meta:
                    continue
                rel = skill_dir.relative_to(root)
                parts = rel.parts
                cat = parts[0] if len(parts) > 1 else "(根目录)"
                slug = skill_dir.name
                n_scripts = 0
                sdir = skill_dir / "scripts"
                if sdir.is_dir():
                    try:
                        n_scripts = len([f for f in sdir.iterdir()
                                         if f.is_file() and not f.name.startswith(".")])
                    except Exception:
                        n_scripts = 0
                rdir = skill_dir / "references"
                try:
                    n_refs = len(list(rdir.glob("*.md"))) if rdir.is_dir() else 0
                except Exception:
                    n_refs = 0
                # 精选命令只挂到「我的技能」，避免 Hermes 自带 / Claude 里同名 skill 跟着串味
                quick = (cmds.get(slug) or []) if source == "hermes" else []
                out.append({
                    "name": meta["name"],
                    "slug": slug,
                    "description": meta["description"][:400],
                    "version": meta["version"],
                    "keywords": meta["keywords"],
                    "source": source,
                    "source_label": SKILL_SOURCE_LABEL.get(source, source),
                    "category": cat,
                    "category_label": SKILL_CATEGORY_LABEL.get(cat, cat),
                    "path": str(skill_dir),
                    "rel": str(rel),
                    "scripts": n_scripts,
                    "refs": n_refs,
                    "commands": quick or [{
                        "label": "打开交互对话（加载本 skill）",
                        "cmd": "hermes chat --skills %s" % slug,
                    }],
                    "has_quick": bool(quick),
                })
    # 有精选命令的排最前，其次自己的技能，再按分类与名字
    out.sort(key=lambda s: (not s["has_quick"], s["source"] != "hermes",
                            s["category"], s["slug"]))
    return out


# ---------------------------------------------------------------
# Skill 使用统计 — 扫 Hermes session 历史，看每个 skill 实际被加载过几次
# 信号：skill_view 工具成功返回体里的 {"success": true, "name": "<slug>"}
# 分「交互会话」与「cron 自动会话」—— 交互次数才是真实常用度
# 全量扫约 4-5s（1600+ 文件），所以按 sessions 目录指纹缓存 + 落盘
# ---------------------------------------------------------------
SKILL_SESSIONS_DIR = Path.home() / ".hermes" / "sessions"
SKILL_USAGE_CACHE_FILE = ROOT / "skill_usage_cache.json"
_SKILL_USAGE_CACHE = {"key": None, "data": {}}
_SKILL_LOAD_RE = re.compile(r'\\"success\\":\s*true,\s*\\"name\\":\s*\\"([A-Za-z0-9_.\-]+)\\"')
_SKILL_PLATFORM_RE = re.compile(r'"platform":\s*"([a-z_]+)"')

# 「最近用过」的复合排序：次数 × 时间衰减（半衰期 30 天）× 保留降权
# 只看次数会让「很早以前用过很多次」的 skill 长期霸榜；只看最近又会让偶发一次的上榜
SKILL_HOT_HALF_LIFE_DAYS = 30.0
SKILL_RESERVED_PENALTY = 0.3          # 「保留但暂不启用」默认降权系数
SKILL_RESERVED_FILE = ROOT / "skill_reserved.json"


def _load_skill_reserved() -> dict:
    """保留但暂不启用的 skill：{slug: {label, note, since, penalty}}"""
    try:
        blob = json.loads(SKILL_RESERVED_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {k: v for k, v in blob.items()
            if not k.startswith("_") and isinstance(v, dict)}


def _usage_score(v: dict, reserved_penalty: float = 1.0) -> tuple:
    """复合评分 = 交互次数 × 0.5^(距今天数/30) × 保留降权  → (score, days)
    只被 cron 用过的给一个很低的底（×0.15），保留可见但不参与「常用」争夺。"""
    last = float(v.get("last") or 0)
    if last:
        days = max(0.0, (time.time() - last) / 86400.0)
        decay = 0.5 ** (days / SKILL_HOT_HALF_LIFE_DAYS)
    else:
        days, decay = 9999.0, 0.0
    base = v.get("interactive") or 0
    if not base:
        base = (v.get("count") or 0) * 0.15
    return round(base * decay * reserved_penalty, 2), round(days, 2)


def _sessions_key() -> tuple:
    """session 目录指纹：文件数 + 最新 mtime + 总字节。不变就不重扫"""
    try:
        files = list(SKILL_SESSIONS_DIR.glob("session_*.json"))
    except Exception:
        return (0, 0, 0)
    newest, total = 0.0, 0
    for fp in files:
        try:
            st = fp.stat()
        except OSError:
            continue
        if st.st_mtime > newest:
            newest = st.st_mtime
        total += st.st_size
    return (len(files), int(newest), total)


def _write_usage_cache(key, usage):
    try:
        SKILL_USAGE_CACHE_FILE.write_text(
            json.dumps({"key": list(key), "data": usage}, ensure_ascii=False),
            encoding="utf-8")
    except Exception:
        pass


def _scan_skill_usage(force: bool = False) -> dict:
    """{slug: {count, cron, interactive, last, last_str}}"""
    key = _sessions_key()
    if not force and _SKILL_USAGE_CACHE["key"] == key:
        return _SKILL_USAGE_CACHE["data"]
    if not force:                       # 进程刚重启：指纹没变就直接读落盘缓存
        try:
            blob = json.loads(SKILL_USAGE_CACHE_FILE.read_text(encoding="utf-8"))
            if list(blob.get("key") or []) == list(key):
                data = blob.get("data") or {}
                _SKILL_USAGE_CACHE.update({"key": key, "data": data})
                return data
        except Exception:
            pass
    try:
        files = list(SKILL_SESSIONS_DIR.glob("session_*.json"))
    except Exception:
        files = []
    usage = {}
    for fp in files:
        try:
            txt = fp.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        names = set(_SKILL_LOAD_RE.findall(txt))
        if not names:
            continue
        pf = _SKILL_PLATFORM_RE.search(txt[:2000])
        plat = pf.group(1) if pf else "?"
        try:
            mt = fp.stat().st_mtime
        except OSError:
            mt = 0.0
        for name in names:
            u = usage.setdefault(name, {"count": 0, "cron": 0, "interactive": 0, "last": 0.0})
            u["count"] += 1
            if plat == "cron":
                u["cron"] += 1
            else:
                u["interactive"] += 1
            if mt > u["last"]:
                u["last"] = mt
    for u in usage.values():
        u["last_str"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(u["last"])) if u["last"] else ""
    _SKILL_USAGE_CACHE.update({"key": key, "data": usage})
    _write_usage_cache(key, usage)
    return usage


def _attach_skill_usage(skills: list, usage: dict, top_n: int = 15) -> dict:
    """把使用次数挂到每条 skill 上，并算出「最近用过 TOP N」+「已归档但仍在被调用」

    排序口径（浩哥要的「一方面次数，一方面最近时间」）：
        score = 交互次数 × 时间衰减(半衰期 30 天) × 保留降权(默认 0.3)
    同时保留原始 interactive / cron / last，前端可切成「按次数」或「按最近」。
    """
    reserved = _load_skill_reserved()
    bykey = {}
    for s in skills:
        bykey.setdefault(s["slug"], s)
        bykey.setdefault(s["name"], s)
    for s in skills:
        r = reserved.get(s["slug"]) or reserved.get(s["name"])
        if r:
            s["reserved"] = True
            s["reserved_note"] = r.get("note") or "保留但暂不启用"
            s["reserved_by"] = list(r.get("still_used_by") or [])
    used = 0
    for s in skills:
        u = usage.get(s["slug"]) or usage.get(s["name"])
        if u:
            used += 1
            s["usage"] = {"count": u["count"], "cron": u["cron"],
                          "interactive": u["interactive"], "last": u["last_str"],
                          "last_ts": int(u.get("last") or 0),
                          "score": _usage_score(u, 1.0)[0]}

    rows = []
    for k, v in usage.items():
        s = bykey.get(k)
        r = reserved.get(k) or (reserved.get(s["name"]) if s else None) or {}
        penalty = float(r.get("penalty") or SKILL_RESERVED_PENALTY) if r else 1.0
        score, days = _usage_score(v, penalty)
        rows.append({
            "slug": k, "name": s["name"] if s else k,
            "category_label": s["category_label"] if s else "（已归档 / 不在库里）",
            "source_label": s["source_label"] if s else "-",
            "in_library": bool(s), "has_quick": bool(s and s["has_quick"]),
            "reserved": bool(r), "reserved_note": r.get("note") if r else "",
            "reserved_by": list(r.get("still_used_by") or []) if r else [],
            "count": v["count"], "cron": v["cron"], "interactive": v["interactive"],
            "last": v["last_str"], "last_ts": int(v.get("last") or 0),
            "days": days, "score": score,
        })

    # 主排序 = 复合评分；分数相同再看次数与最近时间
    rows.sort(key=lambda x: (-x["score"], -x["interactive"], -x["last_ts"]))
    hot = [r for r in rows if r["in_library"] and r["interactive"] > 0][:top_n]
    archived = [r for r in rows if not r["in_library"]][:15]
    reserved_rows = [r for r in rows if r["reserved"]]
    return {
        "top_used": hot, "archived_used": archived,
        "reserved_used": reserved_rows,
        "used_skills": used, "usage_total": sum(v["count"] for v in usage.values()),
        "score_rule": {"half_life_days": SKILL_HOT_HALF_LIFE_DAYS,
                       "reserved_penalty": SKILL_RESERVED_PENALTY,
                       "formula": "交互次数 × 0.5^(距今天数/30) × 保留降权"},
    }


def _skills_summary(skills: list) -> dict:
    def tally(key):
        d = {}
        for s in skills:
            d[s[key]] = d.get(s[key], 0) + 1
        return d
    return {
        "total": len(skills),
        "by_source": tally("source"),
        "by_category": tally("category"),
        "with_quick": sum(1 for s in skills if s["has_quick"]),
        "with_scripts": sum(1 for s in skills if s["scripts"]),
        "reserved": sum(1 for s in skills if s.get("reserved")),
    }


@app.get("/api/skills")
def get_skills(refresh: int = 0):
    """refresh=1 强制重扫 session 历史（平时走指纹缓存）"""
    skills = _scan_skills()
    usage = _scan_skill_usage(force=bool(refresh))
    summ = _skills_summary(skills)
    summ.update(_attach_skill_usage(skills, usage))
    return {"skills": skills, "summary": summ}


@app.get("/api/knowledge/ledger")
def knowledge_ledger(days: int = 90, refresh: int = 0):
    """三层知识索引：L1 任务台账 / L2 接口台账 / L3 知识台账 + 待复验队列

    days: 超过多少天没动就算「该复验了」（默认 90）
    refresh=1: 跳过 3 分钟内存缓存，强制重扫 skills 目录
    """
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from knowledge_ledger import build as _build_knowledge  # noqa: PLC0415
        return _build_knowledge(stale_days=days, force=bool(refresh))
    except Exception as e:  # 索引炸了不能把整个工作台带下水
        return {"available": False, "error": f"{type(e).__name__}: {e}",
                "stats": {}, "l1": {}, "l2": {}, "l3": {}, "todo": {}}


@app.get("/api/skills/usage")
def skills_usage(refresh: int = 0):
    """单独的用量接口：{usage, top_used, archived_used, reserved_used, used_skills, usage_total}"""
    usage = _scan_skill_usage(force=bool(refresh))
    info = _attach_skill_usage(_scan_skills(), usage)
    return {"usage": usage, **info}


def _hot_mark(row: dict) -> str:
    """速查表里的行尾标记：归档 / 保留（暂不启用）"""
    tags = []
    if not row.get("in_library"):
        tags.append("已归档")
    if row.get("reserved"):
        tags.append("保留·暂不启用")
    return "（%s）" % " / ".join(tags) if tags else ""


@app.get("/api/skills/cheatsheet")
def skills_cheatsheet():
    """导出速查表（markdown 文本；前端可一键复制或下载）"""
    skills = _scan_skills()
    info = _attach_skill_usage(skills, _scan_skill_usage())
    quick = [s for s in skills if s["has_quick"]]
    lines = ["# Hermes 技能速查表", "",
             "> 共 %d 个 skill（其中 %d 个带常用命令，%d 个用过） · 生成于 %s"
             % (len(skills), len(quick), info["used_skills"], time.strftime("%Y-%m-%d %H:%M")), ""]
    if info["top_used"]:
        lines += ["## 〇、最近用过（次数 × 最近使用时间 复合排序）", ""]
        for i, s in enumerate(info["top_used"], 1):
            lines.append("%d. **%s** — 交互 %d 次 / 自动 %d 次，最近 %s，评分 %.1f"
                         % (i, s["name"], s["interactive"], s["cron"], s["last"], s["score"]))
        lines.append("")
    if info.get("reserved_used"):
        lines += ["### 保留但暂不启用（留着手头，不占优先位）", ""]
        for s in info["reserved_used"]:
            lines.append("- **%s** — %s（交互 %d 次，最近 %s）"
                         % (s["slug"], s.get("reserved_note") or "保留备用",
                            s["interactive"], s["last"]))
            for who in (s.get("reserved_by") or []):
                lines.append("  - 仍在被调用：%s" % who)
        lines.append("")
    if quick:
        lines += ["## 一、常用命令（照着复制）", ""]
        for s in quick:
            lines.append("### %s  ·  %s" % (s["name"], s["category_label"]))
            if s["description"]:
                lines += ["", s["description"]]
            lines.append("")
            for c in s["commands"]:
                lines.append("- **%s**" % c.get("label", "命令"))
                if c.get("cwd"):
                    lines.append("  - 目录：`%s`" % c["cwd"])
                lines += ["  ```bash", "  %s" % c["cmd"], "  ```"]
                if c.get("note"):
                    lines.append("  - %s" % c["note"])
            lines.append("")
    lines += ["## 二、全部技能（按分类）", ""]
    cats = {}
    for s in skills:
        cats.setdefault(s["category_label"], []).append(s)
    for cat in sorted(cats):
        lines += ["### %s（%d）" % (cat, len(cats[cat])), ""]
        for s in sorted(cats[cat], key=lambda x: x["slug"]):
            desc = (s["description"] or "").replace("\n", " ")[:120]
            mark = "（保留·暂不启用）" if s.get("reserved") else ""
            lines.append("- **%s**（`%s` · %s）%s — %s"
                         % (s["name"], s["slug"], s["source_label"], mark, desc))
        lines.append("")
    return PlainTextResponse(
        "\n".join(lines),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="hermes-skills-cheatsheet.md"'},
    )


def _find_skill(slug: str) -> dict | None:
    for s in _scan_skills():
        if s["slug"] == slug:
            return s
    return None


# ---------------------------------------------------------------
# Skill 启动器 — 点卡片在原生终端/Terminal.app 打开 hermes chat --skills
# 多轮/记忆/流式/工具全由 Hermes 原生完成，工作台只负责"打开对话"。
# 优先用 open -a Terminal 触发 macOS 原生终端；失败则 osascript。
# ---------------------------------------------------------------
def _shell_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


@app.post("/api/skill/open")
def open_skill(payload: dict):
    """打开一个 skill 的交互式对话。payload: {slug, query?, project_dir?}
    - 在 macOS Terminal.app 新窗口跑 hermes chat --skills <skill> [可带初句]
    """
    slug = (payload or {}).get("slug", "")
    if not slug:
        return {"ok": False, "error": "缺少 slug"}
    skill = _find_skill(slug)
    if not skill:
        return {"ok": False, "error": "未找到 skill %s" % slug}

    # hermes chat 交互模式（带 skill 加载）
    cmd = "hermes chat --skills %s" % _shell_escape(skill["slug"])
    initial = (payload or {}).get("query", "").strip()
    if initial:
        cmd += " '%s'" % _shell_escape(initial)

    # 尝试用 Terminal.app 打开（AppleScript 弹新窗口）
    apple_script = (
        'tell application "Terminal"\n'
        '  activate\n'
        '  do script "clear; %s; echo; echo \\"[done: EXIT $?]\\", read -p \\"回车关闭窗口...\\""\n'
        'end tell' % cmd.replace('\\', '\\\\').replace('"', '\\"'))
    try:
        p = subprocess.run(
            ["osascript", "-e", apple_script],
            capture_output=True, text=True, timeout=15)
        if p.returncode == 0:
            return {"ok": True, "msg": "已在 Terminal 打开 %s 对话" % skill["name"],
                    "skill": skill["slug"], "source": skill["source"]}
        return {"ok": False, "error": "osascript 打开失败: %s" % (p.stderr.strip() or "未知"), "skill": slug}
    except Exception as e:
        return {"ok": False, "error": str(e), "skill": slug}


@app.post("/api/project/open-chat")
def open_project_chat(payload: dict):
    """项目对话启动器: 在项目目录打开 hermes chat, 已有会话则续接不重复新建.
    - 已有会话: 立即弹 Terminal --resume <id> (快路径)
    - 首次: 后台线程建会话(拿 session_id 存档), 建好后弹 Terminal --resume
    payload: {proj_id}
    """
    proj_id = (payload or {}).get("proj_id", "")
    if not proj_id:
        return {"ok": False, "error": "缺少 proj_id"}
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    proj = _find_proj(cfg, proj_id)
    if not proj:
        return {"ok": False, "error": "未找到项目 %s" % proj_id}
    path = _resolve(proj.get("projectPath") or proj.get("runDir") or "")
    if not path.is_dir():
        return {"ok": False, "error": "目录不存在: %s" % path}
    run_dir = _resolve(proj.get("runDir") or str(path)) or path

    # 并发保护: 同一项目同时只建一个会话
    with _lock:
        if proj_id in _sess_building:
            return {"ok": True, "msg": "正在为该项目的对话会话… 建好后会自动打开", "building": True, "proj": proj_id}

    sessions = _load_proj_sessions()
    rec = sessions.get(proj_id) or {}
    sid = rec.get("session_id", "")

    if sid:
        # 快路径: 已有会话, 立即续接
        cmd = "hermes chat --resume %s" % _shell_escape(sid)
        ok, err = _spawn_terminal_run(run_dir, cmd)
        if not ok:
            return {"ok": False, "error": err, "proj": proj_id}
        return {"ok": True, "msg": "已续接 %s 项目对话" % proj["name"],
                "resumed": True, "session_id": sid, "proj": proj_id}

    # 首次: 后台建会话
    with _lock:
        _sess_building.add(proj_id)
    def _build_later():
        try:
            _create_project_session(proj, run_dir)
        finally:
            with _lock:
                _sess_building.discard(proj_id)
    threading.Thread(target=_build_later, daemon=True).start()
    return {"ok": True, "msg": "正在为 %s 创建专属对话会话… 建好后自动打开（约 30-60 秒）" % proj["name"],
            "building": True, "proj": proj_id}


_sess_building = set()


def _create_project_session(proj: dict, run_dir: Path) -> None:
    """后台建会话: hermes chat -q -Q 建一条, 拿 session_id 存档, 再弹 Terminal --resume"""
    proj_id = proj["id"]
    try:
        probe = subprocess.run(
            ["hermes", "chat", "-q", "你好，这是「%s」项目的工作对话，后续我会在这里和你讨论这个项目的开发、调试和迭代。" % proj["name"], "-Q"],
            cwd=str(run_dir), capture_output=True, text=True, timeout=240)
    except Exception:
        return
    sid = _extract_session(probe.stdout + "\n" + probe.stderr)
    if not sid:
        # 建会话失败, 至少打开一个普通对话
        _spawn_terminal_run(run_dir, "hermes chat")
        return
    sessions = _load_proj_sessions()
    sessions[proj_id] = {"session_id": sid, "name": proj["name"],
                         "created": time.strftime("%Y-%m-%d %H:%M:%S")}
    _save_proj_sessions(sessions)
    cmd = "hermes chat --resume %s" % _shell_escape(sid)
    _spawn_terminal_run(run_dir, cmd)


def _spawn_terminal_run(run_dir: Path, cmd: str):
    """在 Terminal.app 新窗口: cd 到 run_dir 后运行 cmd"""
    cd = _shell_escape(str(run_dir))
    if not cd.startswith("/"):
        cd = "/" + cd
    apple_script = (
        'tell application "Terminal"\n'
        '  activate\n'
        '  do script "cd %s && %s; echo; read -p \\"回车关闭窗口...\\""\n'
        'end tell' % (cd, cmd.replace("\\", "\\\\").replace('"', '\\"')))
    try:
        p = subprocess.run(["osascript", "-e", apple_script],
                           capture_output=True, text=True, timeout=15)
        if p.returncode != 0:
            return False, "osascript 打开失败: %s" % (p.stderr.strip() or "未知")
        return True, None
    except Exception as e:
        return False, str(e)


def _extract_session(text: str) -> str:
    """从 hermes chat 输出中提取 session_id (格式 20260904_160314_abc31e, 打在 stderr/含 session_id:)"""
    # 直接匹配时间戳格式 id, 不依赖前面的 session/session_id 关键词(其前后缀多变)
    m = re.search(r"([0-9]{8}_[0-9]{6}_[a-f0-9]{6})", text)
    return m.group(1) if m else ""


def _load_proj_sessions() -> dict:
    f = ROOT / "project_sessions.json"
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _save_proj_sessions(d: dict) -> None:
    (ROOT / "project_sessions.json").write_text(
        json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


@app.get("/api/skill/favorites")
def skill_favorites():
    """返回收藏的 skill key 列表 (key = slug+source), 有序"""
    return {"favorites": _load_skill_favs()}


@app.post("/api/skill/favorite")
def skill_favorite(payload: dict):
    """收藏/取消收藏 skill。payload: {key, favorite: bool}"""
    key = (payload or {}).get("key", "")
    favorite = bool((payload or {}).get("favorite", True))
    if not key:
        return {"ok": False, "error": "缺少 key"}
    favs = _load_skill_favs()
    if favorite and key not in favs:
        favs.append(key)
    if not favorite and key in favs:
        favs.remove(key)
    _save_skill_favs(favs)
    return {"ok": True, "favorites": favs}


def _load_skill_favs() -> list:
    f = ROOT / "skill_favorites.json"
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            pass
    return []


def _save_skill_favs(d: list) -> None:
    (ROOT / "skill_favorites.json").write_text(
        json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


@app.get("/api/project/sessions")
def project_sessions():
    """列出各项目的已建会话 (proj_id -> {session_id, name, created})"""
    return {"sessions": _load_proj_sessions()}


# ---------------------------------------------------------------
# 自动化任务 — 读取 Hermes cron jobs.json + 启停
# ---------------------------------------------------------------
CRON_JOBS = Path.home() / ".hermes" / "cron" / "jobs.json"
CRON_OUT = Path.home() / ".hermes" / "cron" / "output"


def _cron_status_tags(j: dict):
    """根据 last_status/last_error/state 推导状态标签"""
    if str(j.get("enabled")) != "True":
        return {"tag": "paused", "color": "default", "text": "已暂停"}
    st = j.get("last_status")
    if j.get("last_error") and st != "ok":
        return {"tag": "error", "color": "red", "text": "运行失败"}
    if st == "error":
        return {"tag": "error", "color": "red", "text": "上次失败"}
    if st == "ok":
        return {"tag": "ok", "color": "green", "text": "正常"}
    if j.get("last_run_at") is None:
        return {"tag": "pending", "color": "orange", "text": "未运行"}
    return {"tag": "ok", "color": "green", "text": "正常"}


@app.get("/api/system/cron")
def system_cron():
    """列出所有 Hermes cron 任务 + 状态 + 最近日志"""
    jobs = []
    if CRON_JOBS.exists():
        try:
            data = json.loads(CRON_JOBS.read_text(encoding="utf-8"))
            raw = data.get("jobs", [])
            if isinstance(raw, dict):
                raw = list(raw.values())
            for j in raw:
                status = _cron_status_tags(j)
                # 读最近一次日志 (output/<id>-<ts>.json 或 <id>.json)
                log = None
                if CRON_OUT.is_dir():
                    cand = sorted(CRON_OUT.glob(f"{j.get('id')}*"))
                    if cand:
                        try:
                            log = cand[-1].read_text(encoding="utf-8")[:600]
                        except Exception:
                            pass
                jobs.append({
                    "id": j.get("id"),
                    "name": j.get("name"),
                    "schedule": j.get("schedule_display") or (j.get("schedule") or {}).get("display"),
                    "enabled": str(j.get("enabled")) == "True",
                    "state": j.get("state"),
                    "last_run": j.get("last_run_at"),
                    "next_run": j.get("next_run_at"),
                    "last_status": j.get("last_status"),
                    "last_error": (j.get("last_error") or "")[:200],
                    "completed": (j.get("repeat") or {}).get("completed"),
                    "deliver": j.get("deliver"),
                    "script": j.get("script"),
                    "tag": status["tag"], "color": status["color"], "status_text": status["text"],
                    "recent_log": log,
                })
        except Exception as e:
            return {"ok": False, "error": str(e), "jobs": []}
    return {"ok": True, "jobs": jobs, "scheduler": _cron_scheduler_status()}


def _cron_scheduler_status():
    """检查 cron scheduler 是否在运行"""
    try:
        r = subprocess.run(["hermes", "cron", "status"], capture_output=True, text=True, timeout=20)
        return r.stdout.strip() or r.stderr.strip()
    except Exception as e:
        return str(e)


@app.post("/api/system/cron/toggle")
def cron_toggle(payload: dict):
    """启用/暂停 cron 任务。payload: {id, enabled: bool}"""
    cid = (payload or {}).get("id", "")
    enable = bool((payload or {}).get("enabled", True))
    if not cid:
        return {"ok": False, "error": "缺少 task id"}
    cmd = ["hermes", "cron", "resume" if enable else "pause", cid]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            return {"ok": True, "msg": f"{'已启用' if enable else '已暂停'} {cid}", "out": r.stdout.strip()}
        return {"ok": False, "error": r.stderr.strip() or r.stdout.strip()}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.post("/api/system/cron/run")
def cron_run(payload: dict):
    """立即运行一次 cron 任务。payload: {id}"""
    cid = (payload or {}).get("id", "")
    if not cid:
        return {"ok": False, "error": "缺少 task id"}
    try:
        r = subprocess.run(["hermes", "cron", "run", cid], capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            return {"ok": True, "msg": f"已触发运行 {cid}", "out": r.stdout.strip()}
        return {"ok": False, "error": r.stderr.strip() or r.stdout.strip()}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ---------------------------------------------------------------
# 活动时间线 — 统计各项目 git 最近提交
# ---------------------------------------------------------------
@app.get("/api/evolve/status")
def evolve_status():
    """进化系统状态 — 手机可查看"""
    state_dir = os.path.expanduser("~/.hermes/scripts/evolve/state")
    result = {"running": False, "phase": "idle", "report": None, "plan": None, "executed": None}
    if os.path.exists(f"{state_dir}/RUNNING"):
        result["running"] = True
        result["phase"] = open(f"{state_dir}/phase").read().strip() if os.path.exists(f"{state_dir}/phase") else "unknown"
        result["start_time"] = open(f"{state_dir}/start_time").read().strip() if os.path.exists(f"{state_dir}/start_time") else ""
    if os.path.exists(f"{state_dir}/plan.md"):
        result["plan"] = open(f"{state_dir}/plan.md").read()
    if os.path.exists(f"{state_dir}/executed.md"):
        result["executed"] = open(f"{state_dir}/executed.md").read()
    if os.path.exists(f"{state_dir}/report.md"):
        result["report"] = open(f"{state_dir}/report.md").read()
    return result


@app.get("/api/evolve/report")
def evolve_report():
    """进化报告 — 手机可查看"""
    report_file = os.path.expanduser("~/.hermes/scripts/evolve/state/report.md")
    if os.path.exists(report_file):
        return {"content": open(report_file).read(), "time": os.path.getmtime(report_file)}
    return {"content": "暂无报告", "time": 0}


@app.get("/api/evolve/log")
def evolve_log():
    """进化日志 — 手机可查看"""
    import datetime
    log_file = os.path.expanduser(f"~/.hermes/scripts/evolve/logs/evolve-{datetime.datetime.now().strftime('%Y-%m-%d')}.log")
    if os.path.exists(log_file):
        lines = open(log_file).readlines()
        return {"lines": lines[-50:], "total": len(lines)}
    return {"lines": [], "total": 0}


@app.get("/api/activity")
def activity():
    """扫描各项目最近的 git 提交, 拼出活动时间线"""
    events = []
    cfg = _load_config()
    for cat in cfg["categories"]:
        for p in cat["projects"]:
            if not p.get("git", {}).get("isGit"):
                continue
            try:
                r = subprocess.run(
                    ["git", "-C", p["path"], "log", "-5", "--pretty=%h|%ad|%s", "--date=format:%m-%d %H:%M"],
                    capture_output=True, text=True, timeout=8)
                for line in r.stdout.strip().splitlines():
                    if "|" not in line:
                        continue
                    h, when, subj = line.split("|", 2)
                    events.append({
                        "proj_id": p["id"], "proj_name": p["name"], "cat": cat["name"],
                        "hash": h, "when": when, "subject": subj[:80], "path": p["path"],
                    })
            except Exception:
                continue
    events.sort(key=lambda e: (e["when"] is None, e["when"]), reverse=True)
    return {"events": events[:80], "total": len(events)}


# ---------------------------------------------------------------
# 系统设置 — 本机环境自检
# ---------------------------------------------------------------
@app.get("/api/system/env")
def system_env():
    """检测本机 agent 环境: skill/项目/服务/版本"""
    import platform
    skills = len(_scan_skills())
    cats = _load_config()
    proj_count = sum(len(c["projects"]) for c in cats["categories"])
    running = [p["name"] for c in cats["categories"] for p in c["projects"] if p.get("active")]
    env_info = {
        "os": f"{platform.system()} {platform.machine()}",
        "python": sys.version.split()[0],
        "hermes": _hermes_version(),
        "skills": skills,
        "projects": proj_count,
        "running": running,
        "sessions": len(_load_proj_sessions()),
        "favorites": len(_load_skill_favs()),
    }
    return env_info


def _hermes_version():
    try:
        r = subprocess.run(["hermes", "--version"], capture_output=True, text=True, timeout=15)
        return (r.stdout.strip() or r.stderr.strip()).splitlines()[0][:40]
    except Exception:
        return "unknown"


# ---------------------------------------------------------------
# 知识库 — llm-wiki 统计 + 搜索
# ---------------------------------------------------------------
LLM_WIKI_SCRIPTS = Path.home() / "Downloads" / "笔记" / "笔记" / ".claude" / "skills" / "llm-wiki" / "scripts"
WIKI_ROOT = Path.home() / "Downloads" / "笔记" / "笔记" / "wiki"


@app.get("/api/wiki/stats")
def wiki_stats():
    """llm-wiki 内容统计 (entities/topics/sources/synthesis 计数)"""
    def count(sub):
        d = WIKI_ROOT / sub
        return len([f for f in d.glob("*.md")]) if d.is_dir() else 0
    return {
        "entities": count("entities"), "topics": count("topics"),
        "sources": count("sources"), "synthesis": count("synthesis"),
        "root": str(WIKI_ROOT),
    }


@app.get("/api/wiki/search")
def wiki_search(q: str = ""):
    """调用 llm-wiki search.sh 搜索"""
    if not q:
        return {"ok": False, "error": "缺少搜索词 q"}
    script = LLM_WIKI_SCRIPTS / "search.sh"
    if not script.exists():
        return {"ok": False, "error": "llm-wiki search.sh 不存在"}
    try:
        r = subprocess.run(["bash", str(script), "search", str(WIKI_ROOT), q, "--max-results", "10"],
                           capture_output=True, text=True, timeout=60)
        # search.sh 输出可能是结构化文本, 直接返回原文让前端展示
        text = (r.stdout or r.stderr)[:4000]
        return {"ok": r.returncode == 0, "output": text, "query": q}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "搜索超时(60s)"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# 轻推集成 — 数据目录 (会话/任务/每日总结)
QINGTUI_DATA = ROOT / "qingtui_data"
QINGTUI_DATA.mkdir(exist_ok=True)
QINGTUI_WATCH = QINGTUI_DATA / "watch.json"   # 监控的会话清单 (用户选定)


# ---------------------------------------------------------------
# 轻推 (Qingtui) — 会话发现 / 每日总结 / 任务提取
# SQLite 直读方案, 不依赖调试端口 9222
# ---------------------------------------------------------------
def _load_watch():
    """读取监控会话清单: [{cid, type, name}, ...]"""
    if QINGTUI_WATCH.exists():
        try:
            return json.loads(QINGTUI_WATCH.read_text(encoding="utf-8")).get("sessions", [])
        except Exception:
            pass
    return []


def _save_watch(sessions):
    QINGTUI_WATCH.write_text(json.dumps({"sessions": sessions}, ensure_ascii=False, indent=1), encoding="utf-8")


@app.get("/api/qingtui/sessions")
def qt_sessions():
    """列出全部最近会话 (从 SQLite 直读)."""
    try:
        from timeline.qingtui_sqlite import list_sessions_sqlite, db_exists
    except ImportError:
        return {"ok": False, "error": "qingtui_sqlite 模块未就绪", "sessions": []}
    if not db_exists():
        return {"ok": False, "error": "轻推数据库不存在 (csp4.db)", "sessions": []}
    return {"ok": True, "sessions": list_sessions_sqlite(recent_days=7)}


@app.get("/api/qingtui/watch")
def qt_watch_list():
    """获取已选定的监控会话清单."""
    return {"ok": True, "sessions": _load_watch()}


@app.post("/api/qingtui/watch")
def qt_watch_set(payload: dict):
    """设置监控会话清单. payload: {sessions:[{cid,type,name}, ...]}"""
    sessions = (payload or {}).get("sessions", [])
    if not isinstance(sessions, list):
        return {"ok": False, "error": "sessions 必须是列表"}
    _save_watch(sessions)
    return {"ok": True, "count": len(sessions)}


@app.get("/api/qingtui/daily-summary")
def qt_daily_summary_api(date: str = "", sessions: str = ""):
    """某天的每日总结 (从 SQLite 直读). date=YYYY-MM-DD (默认今天)."""
    try:
        from timeline.qingtui_sqlite import daily_summary_sqlite, db_exists
    except ImportError:
        return {"ok": False, "error": "qingtui_sqlite 模块未就绪"}
    if not db_exists():
        return {"ok": False, "error": "轻推数据库不存在 (csp4.db)"}
    return daily_summary_sqlite(date or None)


@app.get("/api/qingtui/tasks")
def qt_tasks_api(date: str = "", sessions: str = ""):
    """从某天的消息提取待办任务 (SQLite 直读版, 基础关键词识别)."""
    try:
        from timeline.qingtui_sqlite import daily_summary_sqlite, db_exists
    except ImportError:
        return {"ok": False, "error": "qingtui_sqlite 模块未就绪", "tasks": []}
    if not db_exists():
        return {"ok": False, "error": "轻推数据库不存在", "tasks": []}

    # 待办关键词 (承诺/指派/截止/跟进)
    TASK_KEYWORDS = ["待办", "要跟进", "记得", "帮我", "明天", "下周", "尽快", "需要你",
                     "todo", "TODO", "还没", "别忘了", "处理下", "安排", "落实", "会后"]
    d = daily_summary_sqlite(date or None)
    highlights = d.get("achievement", {}).get("highlights", [])
    tasks = []
    for h in highlights:
        text = h.get("text", "")
        kind = h.get("kind", "mine")
        is_mention = kind in ("mention", "at_all")
        matched = [kw for kw in TASK_KEYWORDS if kw in text]
        # @提及 的全部纳入待办关注; 自己发的只纳入含关键词的
        if is_mention or matched:
            tasks.append({
                "id": f"{h.get('session','')}:{h.get('time','')}",
                "text": text,
                "session": h.get("session", ""),
                "time": h.get("time", ""),
                "status": "pending",
                "is_mention": is_mention,
                "kind": kind,
                "keywords": matched,
            })
    return {"ok": True, "tasks": tasks, "total": len(tasks)}


@app.post("/api/qingtui/task/verify")
def qt_task_verify(payload: dict):
    """人工核实任务 (SQLite 直读方案暂不支持)."""
    return {"ok": True, "task_id": (payload or {}).get("task_id", ""),
            "status": (payload or {}).get("status", ""),
            "hint": "SQLite 直读方案暂不支持任务核实, 数据已记录"}


@app.get("/api/qingtui/image-proxy")
def qt_image_proxy(url: str = ""):
    """代理轻推图片/文件 (轻推图片需鉴权, 浏览器无法直接加载).
    当前 qtfile CDN 需要 Electron session cookie, 从外部代理无法获取.
    失败时返回占位 SVG 提示用户在轻推 App 中查看.
    """
    from fastapi.responses import Response
    PLACEHOLDER_SVG = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="120">'
        '<rect fill="#f5f5f5" width="200" height="120" rx="8"/>'
        '<rect x="1" y="1" width="198" height="118" rx="7" fill="none" stroke="#ddd" stroke-width="1" stroke-dasharray="4"/>'
        '<text fill="#999" font-size="32" font-family="sans-serif" text-anchor="middle" x="100" y="52">🖼️</text>'
        '<text fill="#999" font-size="11" font-family="sans-serif" text-anchor="middle" x="100" y="74">图片</text>'
        '<text fill="#bbb" font-size="10" font-family="sans-serif" text-anchor="middle" x="100" y="92">(请在轻推中查看)</text>'
        '</svg>'
    ).encode()
    return Response(content=PLACEHOLDER_SVG, media_type="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/api/qingtui/context")
def qt_context(chat_id: str = "", ts: int = 0, direction: str = "", cursor_ts: int = 0,
               before: int = 20, after: int = 20):
    """消息上下文 (SQLite 直读): 初始按 chat_id+ts 取前后文; direction+cursor_ts 翻页."""
    if not chat_id:
        return {"ok": False, "error": "缺少 chat_id", "messages": []}
    try:
        from timeline.qingtui_sqlite import message_context_sqlite, message_context_page_sqlite
    except ImportError:
        return {"ok": False, "error": "模块未就绪", "messages": []}
    if direction and cursor_ts:
        return message_context_page_sqlite(chat_id, cursor_ts, direction, limit=30)
    if not ts:
        return {"ok": False, "error": "缺少 ts 或翻页游标", "messages": []}
    return message_context_sqlite(chat_id, ts, before, after)


@app.get("/api/qingtui/status")
def qt_status():
    """轻推连接状态自检 (SQLite 直读方案, 不再依赖调试端口)."""
    try:
        from timeline.qingtui_sqlite import db_exists
    except ImportError:
        return {"ok": False, "connected": False, "state": "not_running", "hint": "模块未就绪"}
    if not db_exists():
        return {"ok": False, "connected": False, "state": "not_running",
                "hint": "轻推数据库不存在, 请确认轻推已安装并使用过"}
    return {"ok": True, "connected": True, "state": "ok", "hint": "SQLite 直读正常",
            "watch_count": 0}


@app.post("/api/qingtui/launch")
def qt_launch():
    """一键启动轻推 (SQLite 直读方案: 仅确保轻推运行以更新 csp4.db)."""
    try:
        subprocess.run(["open", "-n", "/Applications/Qingtui.app"],
                       capture_output=True, timeout=10)
        return {"ok": True, "msg": "轻推已启动 (SQLite 直读无需调试端口)"}
    except Exception as e:
        return {"ok": False, "msg": f"启动失败: {e}"}


# ── 轻推群文档 ──

@app.get("/api/qingtui/docs")
def qt_docs(days: int = 7, date: str = "", type: str = "", chat_id: str = "",
            exclude_types: str = "article"):
    """提取轻推消息中的在线文档/文件/链接, 按权重排序, URL去重聚合."""
    try:
        from qingtui_docs import extract_docs
    except ImportError:
        return {"ok": False, "error": "qingtui_docs 模块未就绪"}
    return extract_docs(days=days, date=date, doc_type=type, chat_id=chat_id,
                        exclude_types=exclude_types)


# ── 轻推文档直开 (从 localStorage LevelDB 提取 webofficeUrl) ──

@app.get("/api/qingtui/cached-docs")
def qt_cached_docs():
    """列出轻推 app 缓存的所有文档 webofficeUrl (可在 Chrome 直开)."""
    try:
        from qt_doc_opener import list_cached_docs
    except ImportError:
        return {"ok": False, "error": "qt_doc_opener 模块未就绪"}
    return list_cached_docs()


@app.post("/api/qingtui/open-doc")
def qt_open_doc(payload: dict):
    """用 Chrome 打开指定文档 (从 localStorage 缓存提取 URL)."""
    try:
        from qt_doc_opener import open_doc_in_chrome
    except ImportError:
        return {"ok": False, "error": "qt_doc_opener 模块未就绪"}
    file_id = (payload or {}).get("file_id", "")
    if not file_id:
        return {"ok": False, "error": "缺少 file_id"}
    return open_doc_in_chrome(file_id)


@app.post("/api/qingtui/open-or-generate")
def qt_open_or_generate(payload: dict):
    """打开文档 (刷新 token + 构造 WPS 页面 URL + Chrome 打开)。

    需要配合 Tampermonkey 脚本使用 (拦截 iframe XHR 注入 Authorization 头)。
    脚本: backend/qingtui-wps-auth.user.js
    """
    try:
        from qt_doc_opener import open_doc_with_token
    except ImportError:
        return {"ok": False, "error": "qt_doc_opener 模块未就绪"}
    p = payload or {}
    file_id = p.get("file_id", "")
    if not file_id:
        return {"ok": False, "error": "缺少 file_id"}
    return open_doc_with_token(file_id)


@app.get("/api/qingtui/wps-auth-script")
def qt_wps_auth_script():
    """返回 Tampermonkey 脚本内容 (供前端安装提示)。"""
    import os
    script_path = os.path.join(os.path.dirname(__file__), "qingtui-wps-auth.user.js")
    try:
        with open(script_path, "r") as f:
            content = f.read()
        return {"ok": True, "script": content}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/qingtui/wps-auth-script/download")
def qt_wps_auth_script_download():
    """下载 Tampermonkey 脚本文件。"""
    import os
    from fastapi.responses import Response
    script_path = os.path.join(os.path.dirname(__file__), "qingtui-wps-auth.user.js")
    try:
        with open(script_path, "r") as f:
            content = f.read()
        return Response(
            content=content,
            media_type="application/javascript",
            headers={"Content-Disposition": "attachment; filename=qingtui-wps-auth.user.js"},
        )
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ---------- 智能待办 ----------
@app.get("/api/qingtui/todos")
def qt_todos(status: str = "pending", limit: int = 50):
    """获取待办列表 (pending/confirmed/ignored/all)."""
    try:
        from smart_todo import list_todos
    except ImportError:
        return {"ok": False, "error": "smart_todo 模块未就绪"}
    return list_todos(status=status, limit=limit)


@app.post("/api/qingtui/todos/analyze")
def qt_todos_analyze(payload: dict):
    """触发 AI 分析: 扫描消息 → 评分 → 聚类 → 存储."""
    try:
        from smart_todo import analyze_todos
    except ImportError:
        return {"ok": False, "error": "smart_todo 模块未就绪"}
    days = (payload or {}).get("days", 3)
    min_score = (payload or {}).get("min_score", 20)
    return analyze_todos(days=days, min_score=min_score)


@app.post("/api/qingtui/todos/operate")
def qt_todos_operate(payload: dict):
    """操作待办: confirm/ignore/reopen/delete."""
    try:
        from smart_todo import operate_todo
    except ImportError:
        return {"ok": False, "error": "smart_todo 模块未就绪"}
    todo_id = (payload or {}).get("todo_id")
    action = (payload or {}).get("action")
    if not todo_id or not action:
        return {"ok": False, "error": "缺少 todo_id 或 action"}
    return operate_todo(int(todo_id), action)


@app.post("/api/qingtui/todos/add")
def qt_todos_add(payload: dict):
    """手动添加待办."""
    try:
        from smart_todo import add_manual_todo
    except ImportError:
        return {"ok": False, "error": "smart_todo 模块未就绪"}
    p = payload or {}
    title = p.get("title", "").strip()
    if not title:
        return {"ok": False, "error": "标题不能为空"}
    return add_manual_todo(title, p.get("chat_name", ""), p.get("body", ""))


@app.get("/api/qingtui/todos/learning")
def qt_todos_learning():
    """获取学习模式 (关键词权重 + 群权重)."""
    try:
        from smart_todo import get_learning
    except ImportError:
        return {"ok": False, "error": "smart_todo 模块未就绪"}
    return get_learning()


@app.post("/api/analyze/run")
def analyze_run():
    """(已废弃) — 请使用报告中心的 AI 周报/月报功能代替"""
    return {"ok": False, "error": "已废弃, 请使用报告中心的周报/月报功能"}


@app.get("/api/analyze/latest")
def analyze_latest():
    """(已废弃)"""
    return {"ok": False, "error": "已废弃, 请使用报告中心的周报/月报功能"}


@app.get("/api/analyze/history")
def analyze_history():
    """(已废弃)"""
    return {"ok": False, "error": "已废弃, 请使用报告中心的周报/月报功能"}


# ---------------------------------------------------------------
# 每日日结 — 读取 second-brain-daily 生成的日报
# ---------------------------------------------------------------
DAILY_VAULT = Path.home() / "Downloads" / "笔记" / "笔记" / "PARA 管理" / "0. 周期笔记"
SECOND_BRAIN_CRON_ID = "823dc9de965a"


def _find_daily_files(limit: int = 30) -> list:
    """扫描周期笔记目录, 返回最近 N 个日报文件信息"""
    base = DAILY_VAULT
    if not base.is_dir():
        return []
    files = sorted(base.rglob("*.md"), reverse=True)
    result = []
    for f in files:
        # 文件名格式 YYYY-MM-DD.md
        name = f.stem
        if not re.match(r"\d{4}-\d{2}-\d{2}", name):
            continue
        try:
            stat = f.stat()
        except Exception:
            continue
        # 快速判断是否有 AI 回顾段
        has_ai = False
        try:
            head = f.read_text(encoding="utf-8", errors="ignore")
            has_ai = "🧠 AI 今日回顾" in head
        except Exception:
            pass
        result.append({
            "date": name,
            "path": str(f),
            "size": stat.st_size,
            "mtime": int(stat.st_mtime),
            "has_ai": has_ai,
        })
        if len(result) >= limit:
            break
    return result


def _extract_ai_section(filepath: str) -> str:
    """从日报文件中提取 '## 🧠 AI 今日回顾' 段落"""
    try:
        text = Path(filepath).read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""
    marker = "## 🧠 AI 今日回顾"
    idx = text.find(marker)
    if idx < 0:
        return ""
    rest = text[idx + len(marker):]
    # 截到下一个 ## 标题或文件末尾
    next_h2 = rest.find("\n## ")
    if next_h2 >= 0:
        rest = rest[:next_h2]
    return rest.strip()


@app.get("/api/daily-report/list")
def daily_report_list(limit: int = 20):
    """列出最近的日结报告"""
    files = _find_daily_files(limit)
    return {"reports": files, "total": len(files), "vault": str(DAILY_VAULT)}


@app.get("/api/daily-report/get")
def daily_report_get(date: str = ""):
    """获取指定日期的日结报告内容 (AI 回顾段)"""
    if not date:
        return {"ok": False, "error": "缺少 date 参数"}
    # 在 vault 里找 date.md
    matches = list(DAILY_VAULT.rglob(f"{date}.md"))
    if not matches:
        return {"ok": False, "error": f"未找到 {date} 的日报"}
    fpath = matches[0]
    ai_section = _extract_ai_section(str(fpath))
    try:
        full_text = fpath.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        full_text = ""
    return {
        "ok": True,
        "date": date,
        "path": str(fpath),
        "has_ai": bool(ai_section),
        "ai_section": ai_section,
        "full_length": len(full_text),
    }


@app.post("/api/daily-report/run")
def daily_report_run():
    """手动触发 second-brain-daily 日结"""
    try:
        r = subprocess.run(
            ["hermes", "cron", "run", SECOND_BRAIN_CRON_ID],
            capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            return {"ok": True, "msg": "已触发日结, 约 1-2 分钟后生成",
                    "out": r.stdout.strip()[:200]}
        return {"ok": False, "error": r.stderr.strip() or r.stdout.strip()[:200]}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/config")
def get_config():
    return _load_config()

def _wait_port(port: int, timeout: float = 12.0) -> bool:
    """轮询端口是否已监听(服务真正就绪), 返回是否就绪"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            s = subprocess.run(["lsof", "-iTCP:%d" % port, "-sTCP:LISTEN", "-t"],
                               capture_output=True, text=True)
            if s.stdout.strip():
                return True
        except Exception:
            pass
        time.sleep(0.6)
    return False


def _static_site_ready(sid: str) -> bool:
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    svc, _pr = _find_service_any(cfg, sid)
    return bool(svc and svc.get("kind") == "static" and svc.get("ready"))


@app.post("/api/start/{proj_id}")
def start(proj_id: str):
    with _lock:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
        proj = _find_proj(cfg, proj_id)
        if not proj:
            return {"ok": False, "error": "未找到项目/服务 %s" % proj_id}
        # 零进程静态站: 直接挂载, 无需启动
        if proj.get("kind") == "static" and proj.get("mountMode") == "inline":
            if proj.get("ready"):
                return {"ok": True, "msg": "%s 是零进程静态站, 无需启动, 直接打开即可"
                        % proj.get("name", proj_id), "siteUrl": proj.get("siteUrl"), "static": True}
            return {"ok": False, "error": "静态站点尚未构建 (缺 index.html): %s" % proj.get("staticDir", "")}
        if proj.get("kind") == "static" and not proj.get("canStart"):
            return {"ok": False, "error": "静态站点未配置服务端口 (servePort), 无法起静态服务器"}
        # ★ 静态站端口模式: 先看端口上有没有一个"能正常应答"的服务器。
        #   后端重启后 _procs 是空的, 但上一轮拉起的静态服务器可能还活着 ——
        #   此时直接沿用(adopt), 不要再拉一个(会端口冲突)。
        if proj.get("kind") == "static" and proj.get("mountMode") == "port":
            sp = int(proj.get("servePort") or 0)
            if sp and _http_ok(sp):
                return {"ok": True, "msg": "文档站已在运行 (沿用已存在的静态服务器)",
                        "url": proj.get("url"), "port": sp, "adopted": True,
                        "alreadyRunning": True}
            # 端口占着却不作答 = 僵死的静态服务器 -> 清掉, 下面重新拉起
            if sp and _is_active(sp):
                _free_stale_site_port(sp)
        if proj_id in _procs and _procs[proj_id].poll() is None:
            if _is_active(proj.get("port", 0)) or proj.get("kind") != "web":
                return {"ok": True, "msg": "已在运行"}
        cmd = proj.get("cmd", "")
        if not cmd:
            return {"ok": False, "error": "该服务无启动命令"}
        run_dir = _resolve(proj.get("runDir") or proj.get("projectPath"))
        cmd = _expand_cmd(cmd, run_dir, _resolve(proj.get("projectPath") or str(run_dir)))
        log = ROOT / "logs" / f"{proj_id}.log"
        log.parent.mkdir(exist_ok=True)
        try:
            # ★ 输出直接落文件, 不再用 PIPE + 排水线程。
            #   走 PIPE 时读端属于后端: 后端一重启/被杀, 读端消失, 长驻子进程
            #   之后每写一行日志就 BrokenPipeError。对静态服务器是致命的 ——
            #   它在 send_response() 写响应头之前就炸, 表现为"端口在听但页面空白"。
            #   直写文件后子进程完全不再依赖后端的存活。
            lf = open(log, "wb")
            try:
                proc = subprocess.Popen(
                    cmd, shell=True, cwd=str(run_dir),
                    stdout=lf, stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True)
            finally:
                lf.close()          # 子进程已持有自己的 fd
            _procs[proj_id] = proc
        except Exception as e:
            return {"ok": False, "error": "拉起进程失败: %s" % e}

        # ★ 就绪验证: 有端口才等端口就绪, 否则检查进程存活几秒
        port = proj.get("port", 0)
        started = time.time()
        if port:
            # 静态站端口模式: 必须等"真的能应答", 不能只等 lsof。
            # 否则端口上还占着一个僵死的旧进程时, lsof 会立刻返回成功, 报出
            # "0s 就绪" —— 而实际上我们刚拉起的进程已经因端口冲突退出了。
            is_static_port = proj.get("kind") == "static" and proj.get("mountMode") == "port"
            if is_static_port:
                deadline = time.time() + 12
                ok = False
                while time.time() < deadline:
                    if proc.poll() is not None:      # 自己拉起的进程已退出 -> 不用再等
                        ok = False
                        break
                    if _http_ok(port, timeout=2):
                        ok = True
                        break
                    time.sleep(0.4)
            else:
                ok = _wait_port(port, timeout=12)
            if not ok:
                # 读日志尾部找真实报错, 反馈给前端
                err_tail = ""
                if log.exists():
                    err_tail = "\n".join(log.read_text(encoding="utf-8", errors="ignore")
                                         .splitlines()[-15:])
                # ★ 只清理"本次刚拉起"的这个进程。
                #   早先这里遍历 _procs 全杀 —— 于是一个静态站启动失败,
                #   会把其他正在运行的服务一并毙掉, 属于自己引入的连带故障。
                if proc.poll() is None:
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except Exception:
                        try: proc.kill()
                        except Exception: pass
                _procs.pop(proj_id, None)
                return {"ok": False, "error": "启动失败: 端口 %d %d 秒内未就绪.\n%s"
                        % (port, int(time.time() - started), err_tail)}
            return {"ok": True, "msg": f"已启动 {proj['name']} (pid {proc.pid}, {int(time.time()-started)}s 就绪)"}
        # 无端口: 等它运行几秒确认没立刻崩
        time.sleep(3)
        if proc.poll() is not None:
            err_tail = ""
            if log.exists():
                err_tail = "\n".join(log.read_text(encoding="utf-8", errors="ignore")
                                     .splitlines()[-10:])
            return {"ok": False, "error": "启动失败: 进程很快退出.\n%s" % err_tail}
        return {"ok": True, "msg": f"已启动 {proj['name']} (pid {proc.pid})"}

@app.post("/api/stop/{proj_id}")
def stop(proj_id: str):
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    proj = _find_proj(cfg, proj_id) or {}
    if proj.get("kind") == "static" and proj.get("mountMode") != "port":
        return {"ok": True, "msg": "零进程静态站无进程可停止", "static": True}
    port = proj.get("port", 0)
    killed = False
    with _lock:
        proc = _procs.pop(proj_id, None)
        if proc and proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                killed = True
            except Exception:
                try: proc.terminate()
                except Exception: pass
    # 兜底: 端口还被占着就按"归属"清掉。**不要**用 `pkill -f ":<port>"` ——
    # 那种全局字符串匹配会误杀命令行里恰好含 `:<port>` 的其他进程。
    if port:
        _kill_port_owner(port, [proj.get("runDir", ""), proj.get("projectPath", "")])
    return {"ok": True, "msg": "已停止" if killed else "未发现运行进程", "port": port}

@app.get("/api/status/{proj_id}")
def status(proj_id: str):
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    proj = _find_proj(cfg, proj_id) or {}
    port = proj.get("port", 0)
    log = ROOT / "logs" / f"{proj_id}.log"
    tail = ""
    if log.exists():
        lines = log.read_text(encoding="utf-8", errors="ignore").splitlines()
        tail = "\n".join(lines[-30:])
    kind = proj.get("kind", "web")
    health = ""
    if kind == "static" and proj.get("mountMode") == "inline":
        active = bool(proj.get("ready"))
    elif kind == "static" and proj.get("mountMode") == "port":
        # 静态站必须真发一次 HTTP 请求判活: 进程活着/端口在听不代表能服务
        listening = _is_active(port)
        active = _http_ok(port) if listening else False
        health = "ok" if active else ("no-response" if listening else "down")
    else:
        active = _is_active(port) if port else _pid_alive(proj_id)
    return {"id": proj_id, "active": active, "kind": kind, "port": port,
            "health": health,
            "mountMode": proj.get("mountMode", ""),
            "url": proj.get("url", ""), "siteUrl": proj.get("siteUrl", ""),
            "log": tail}


@app.get("/api/services")
def list_services():
    """把全部项目下的服务平铺成一张表, 供总览/全局快速启停。"""
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    out = []
    for cat in cfg["categories"]:
        for pr in cat["projects"]:
            bp = _build_project(pr)
            for s in bp["services"]:
                out.append({
                    **s,
                    "projectId": pr["id"],
                    "projectName": pr["name"],
                    "projectPath": bp["path"],
                    "category": cat["name"],
                    "git": bp["git"],
                })
    return {"ok": True, "services": out, "total": len(out),
            "running": sum(1 for s in out if s["active"]),
            "staticReady": sum(1 for s in out if s["kind"] == "static" and s["active"])}

def _find_proj(cfg: dict, sid: str):
    """按 id 找可启动目标。先按服务 id 精确匹配, 再按项目 id 取主服务。
    统一返回带 cmd / runDir / port / kind / name / id 的扁平 dict。
    """
    for cat in cfg["categories"]:
        for pr in cat["projects"]:
            p_path = _resolve(pr.get("path", ""))
            for s in _raw_services(pr):
                if s.get("id") == sid:
                    return _build_service(s, p_path)
    for cat in cfg["categories"]:
        for pr in cat["projects"]:
            if pr.get("id") != sid:
                continue
            p_path = _resolve(pr.get("path", ""))
            svcs = [_build_service(s, p_path) for s in _raw_services(pr)]
            main = next((s for s in svcs if s.get("canStart")), None)
            if main:
                return main
            doc = next((s for s in svcs if s["kind"] == "static"), None)
            if doc:
                return doc
            return {"id": sid, "name": pr["name"], "kind": "app", "cmd": "",
                    "runDir": str(p_path), "port": pr.get("port", 0),
                    "url": pr.get("url", ""), "active": False, "canStart": False}
    return None


def _find_service_any(cfg: dict, sid: str):
    """只按服务 id 精确查找 (供静态站挂载用)"""
    for cat in cfg["categories"]:
        for pr in cat["projects"]:
            p_path = _resolve(pr.get("path", ""))
            for s in _raw_services(pr):
                if s.get("id") == sid:
                    return _build_service(s, p_path), pr
    return None, None

def _drain(proc, log: Path):
    """持续把子进程输出写进日志文件"""
    with open(log, "wb") as f:
        try:
            for line in proc.stdout:
                f.write(line)
                f.flush()
        except Exception:
            pass

@app.post("/api/open/{proj_id}")
def open_proj(proj_id: str):
    """用 Finder 打开项目/服务目录"""
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    proj = _find_proj(cfg, proj_id)
    if not proj:
        return {"ok": False, "error": "未找到项目/服务"}
    # 优先服务工作目录, 退回项目根
    path = _resolve(proj.get("runDir") or proj.get("projectPath") or "")
    if not path.is_dir():
        path = _resolve(proj.get("projectPath") or "")
    if not path.is_dir():
        return {"ok": False, "error": "目录不存在: %s" % path}
    subprocess.Popen(["open", str(path)])
    return {"ok": True, "msg": "已打开 %s" % proj.get("name", proj_id)}

@app.get("/api/health")
def health():
    return {"ok": True, "time": time.strftime("%H:%M:%S")}


# ---------------------------------------------------------------
# 统一时间线 (Timeline) — 文件/浏览器/轻推/Git 多源事件汇聚
# ---------------------------------------------------------------
sys.path.insert(0, str(ROOT))
from timeline import (  # noqa: E402
    get_db, run_all_collectors,
)
from timeline.reporter import ensure_project, ensure_projects_from_events  # noqa: E402
from timeline.db import EventDB  # noqa: E402


@app.get("/api/timeline/events")
def timeline_events(date: str = "", source: str = "", category: str = "",
                    limit: int = 100, offset: int = 0, search: str = ""):
    """查询事件时间线."""
    db = get_db()
    events, total = db.query(date=date, source=source, category=category,
                             limit=limit, offset=offset, search=search)
    return {"ok": True, "events": events, "total": total,
            "limit": limit, "offset": offset}


@app.get("/api/timeline/stats")
def timeline_stats(date: str = ""):
    """事件统计聚合."""
    db = get_db()
    return {"ok": True, "stats": db.stats(date=date)}


@app.get("/api/timeline/dates")
def timeline_dates(limit: int = 60):
    """有事件的日期列表."""
    db = get_db()
    return {"ok": True, "dates": db.distinct_dates(limit=limit)}


@app.get("/api/timeline/daily")
def timeline_daily(date: str = ""):
    """某天结构化总结."""
    if not date:
        date = time.strftime("%Y-%m-%d")
    db = get_db()
    return {"ok": True, "summary": db.daily_summary(date)}


@app.get("/api/timeline/channels")
def timeline_channels():
    """各采集渠道的实时状态 + 覆盖情况 + 遗漏说明."""
    import urllib.request
    from timeline.collector import (
        FileCollector, BrowserCollector, GitCollector, QingtuiCollector,
        WATCH_DIRS, CHROME_HISTORY, CHROME_PROFILES, SAFARI_HISTORY,
    )
    from timeline.reporter import APPS_NAME_MAP

    db = get_db()
    channels = []

    # ---- Git 渠道 ----
    gc = GitCollector()
    projs = gc._projects()
    git_projects = [(p, n, (Path(p) / ".git").exists()) for p, n in projs]
    git_with_repo = [x for x in git_projects if x[2]]
    git_count = db._conn().execute("SELECT COUNT(*) FROM events WHERE source='git'").fetchone()[0]
    channels.append({
        "key": "git", "name": "代码提交", "icon": "🔧", "active": True,
        "count": git_count,
        "status": "ok" if git_count else "empty",
        "status_text": f"已采集 {git_count} 条",
        "detail": f"监控 {len(git_with_repo)}/{len(git_projects)} 个 git 仓库",
        "missed": [
            f"「{n}」非 git 目录，未纳入" for p, n, has in git_projects if not has
        ],
    })

    # ---- 浏览器渠道 ----
    chrome_ok = CHROME_HISTORY.exists()
    safari_ok = SAFARI_HISTORY.exists()
    browser_count = db._conn().execute("SELECT COUNT(*) FROM events WHERE source='browser'").fetchone()[0]
    # Safari 数据量极少时, 在说明里标注
    safari_count = 0
    if safari_ok:
        try:
            import sqlite3, tempfile, shutil as _shutil
            _tmp = Path(tempfile.gettempdir()) / f"safari_probe_{os.getpid()}.db"
            _shutil.copy2(str(SAFARI_HISTORY), str(_tmp))
            _c = sqlite3.connect(str(_tmp))
            safari_count = _c.execute("SELECT COUNT(*) FROM history_items").fetchone()[0]
            _c.close()
            _tmp.unlink(missing_ok=True)
        except Exception:
            pass
    browsers = []
    if chrome_ok:
        browsers.append("Chrome")
    if safari_ok and safari_count > 5:
        browsers.append(f"Safari({safari_count})")
    missed = []
    if safari_ok and safari_count <= 5:
        missed.append("Safari 历史极少（几乎不用），主要靠 Chrome")
    if not browsers:
        missed.append("未覆盖 Edge/Firefox/Arc（如使用会遗漏）")
    channels.append({
        "key": "browser", "name": "浏览器访问", "icon": "🌐", "active": bool(browsers),
        "count": browser_count,
        "status": "ok" if browser_count else "empty",
        "status_text": f"已采集 {browser_count} 条",
        "detail": f"覆盖: {', '.join(browsers) or '无'}",
        "missed": missed,
    })

    # ---- 文件渠道 ----
    fc = FileCollector()
    snap = fc._load_snapshot()
    file_count = db._conn().execute("SELECT COUNT(*) FROM events WHERE source='files'").fetchone()[0]
    first_run = not bool(snap)
    channels.append({
        "key": "files", "name": "文件变化", "icon": "📁", "active": True,
        "count": file_count,
        "status": "ok" if not first_run else "init",
        "status_text": f"快照 {len(snap)} 个文件" + ("（首次建快照）" if first_run else ""),
        "detail": f"监控 {len(WATCH_DIRS)} 个目录",
        "missed": [
            "首次运行只建快照，从第二次起才有变更事件",
        ] if first_run else [],
    })

    # ---- 轻推渠道 ----
    # 检查 csp4.db 是否存在 (SQLite 直读方案, 不需要调试端口)
    qingtui_db = HOME / "Library/Application Support/Qingtui/sqlite/344548d972f44d799aeea39ae3e231ba/csp4.db"
    qingtui_db_ok = qingtui_db.exists()
    qingtui_count = db._conn().execute("SELECT COUNT(*) FROM events WHERE source='qingtui'").fetchone()[0]
    if not qingtui_db_ok:
        missed = ["轻推数据库不存在 (csp4.db), 请确认轻推已安装"]
        detail = "数据库未找到"
    elif qingtui_count == 0:
        missed = []
        detail = "数据库在线，待采集"
    else:
        missed = []
        detail = "数据库在线"
    channels.append({
        "key": "qingtui", "name": "轻推消息", "icon": "💬", "active": qingtui_db_ok,
        "count": qingtui_count,
        "status": "ok" if qingtui_count else ("empty" if qingtui_db_ok else "down"),
        "status_text": f"已采集 {qingtui_count} 条" if qingtui_count else ("待采集" if qingtui_db_ok else "未连接"),
        "detail": detail,
        "missed": missed,
    })

    # ---- 未覆盖渠道 (预告) ----
    channels.append({
        "key": "wechat", "name": "微信消息", "icon": "💭", "active": False,
        "count": 0, "status": "planned", "status_text": "未接入",
        "detail": "计划第二期接入",
        "missed": ["微信聊天记录未采集（需确认本机 WeChat 数据格式）"],
    })
    channels.append({
        "key": "others", "name": "其他来源", "icon": "📌", "active": False,
        "count": 0, "status": "planned", "status_text": "可扩展",
        "detail": "邮件/日历/番茄钟/健康数据等",
        "missed": ["邮件、日历、番茄钟、健康等未接入"],
    })

    return {"ok": True, "channels": channels,
            "total": sum(c["count"] for c in channels if c.get("count"))}


@app.post("/api/timeline/collect")
def timeline_collect():
    """手动触发全量采集 (后台执行, 立即返回)."""
    def _run():
        try:
            run_all_collectors()
        except Exception:
            pass
    threading.Thread(target=_run, daemon=True).start()
    return {"ok": True, "msg": "已触发采集, 后台执行中"}


@app.post("/api/timeline/collect/sync")
def timeline_collect_sync():
    """同步采集 (快渠道立即返回, 轻推后台进行)."""
    result = run_all_collectors()
    # 轻推是否在后台采集
    qt_state = result.get("sources", {}).get("qingtui", {})
    background = qt_state.get("status") == "background"
    return {"ok": True, "result": result, "qingtui_background": background}


@app.post("/api/timeline/lifecycle")
def timeline_lifecycle(ttl_days: int = 30):
    """执行数据生命周期: 聚合到 summary → 清理过期事件 → VACUUM."""
    db = get_db()
    try:
        result = db.lifecycle(ttl_days)
        return {"ok": True, "result": result}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/timeline/summary")
def timeline_summary(date: str = "", source: str = ""):
    """查询汇总层统计数据."""
    db = get_db()
    conn = db._conn()
    where = []
    params = []
    if date:
        where.append("date = ?")
        params.append(date)
    if source:
        where.append("source = ?")
        params.append(source)
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    rows = conn.execute(
        f"""SELECT date, source, dimension, dim_key, count, meta
            FROM summary_events {where_sql}
            ORDER BY date DESC, count DESC LIMIT 200""",
        params).fetchall()
    items = [{"date": r[0], "source": r[1], "dimension": r[2],
              "dim_key": r[3], "count": r[4], "meta": json.loads(r[5] or "{}")}
             for r in rows]
    total = conn.execute(
        f"SELECT COUNT(*) FROM summary_events {where_sql}", params).fetchone()[0]
    return {"ok": True, "items": items, "total": total}


@app.post("/api/timeline/daily/preview")
def timeline_daily_preview(payload: dict | None = None):
    """预览日报: AI 总结 + 项目归类 (不落盘)."""
    payload = payload or {}
    date = payload.get("date", "") or time.strftime("%Y-%m-%d")
    try:
        from timeline.daily_report import preview_daily_report
        result = preview_daily_report(date)
        result["ok"] = True
        return result
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.post("/api/timeline/daily/commit")
def timeline_daily_commit(payload: dict | None = None):
    """提交日报: 写入各项目 README + 独立日报文件.

    payload: {date, project_summaries?: {项目名: summary_md}}
    """
    payload = payload or {}
    date = payload.get("date", "") or time.strftime("%Y-%m-%d")
    project_summaries = payload.get("project_summaries", None)
    try:
        from timeline.daily_report import commit_daily_report
        result = commit_daily_report(date, project_summaries)
        result["ok"] = True
        return result
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/timeline/today-overview")
def timeline_today_overview(date: str = ""):
    """今日概览 — 聚合今天的事件、@提及、采集状态."""
    if not date:
        date = time.strftime("%Y-%m-%d")
    try:
        from timeline.today_overview import today_overview
        result = today_overview(date)
        result["ok"] = True
        return result
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.post("/api/timeline/obsidian/projects")
def timeline_obsidian_projects():
    """根据事件库里的项目名, 自动创建缺失的 LifeOS 项目."""
    try:
        db = get_db()
        # 全局扫描 git 事件里的项目名
        events, _ = db.query(source="git", limit=100000)
        created = []
        seen = set()
        for e in events:
            proj = e.get("target", "") or (e.get("meta", {}) or {}).get("project", "")
            if proj and proj not in seen:
                p = ensure_project(proj, display_name=proj)
                if p:
                    seen.add(proj)
                    created.append(p)
        return {"ok": True, "created": [str(p) for p in created],
                "count": len(created)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ─────────────────────────────────────────────────────────────
# 周报 / 月报 API
# ─────────────────────────────────────────────────────────────

@app.get("/api/weekly/list")
def weekly_list():
    try:
        from weekly_api import list_weekly_reports
        return {"ok": True, "weeks": list_weekly_reports()}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/weekly/report")
def weekly_report(week: str = ""):
    if not week:
        return {"ok": False, "error": "缺少 week 参数 (如 2026-W37)"}
    try:
        from weekly_api import get_weekly_report
        r = get_weekly_report(week)
        if r is None:
            return {"ok": False, "error": f"周报 {week} 不存在"}
        return {"ok": True, "report": r}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/weekly/export-md")
def weekly_export_md(week: str = ""):
    if not week:
        return {"ok": False, "error": "缺少 week 参数"}
    try:
        from weekly_api import export_weekly_markdown
        md = export_weekly_markdown(week)
        if md is None:
            return {"ok": False, "error": f"周报 {week} 不存在"}
        return {"ok": True, "markdown": md}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/monthly/list")
def monthly_list():
    try:
        from weekly_api import list_monthly_reports
        return {"ok": True, "months": list_monthly_reports()}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/monthly/report")
def monthly_report(month: str = ""):
    if not month:
        return {"ok": False, "error": "缺少 month 参数 (如 2026-08)"}
    try:
        from weekly_api import get_monthly_report
        r = get_monthly_report(month)
        if r is None:
            return {"ok": False, "error": f"月报 {month} 不存在"}
        return {"ok": True, "report": r}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/monthly/export-md")
def monthly_export_md(month: str = ""):
    if not month:
        return {"ok": False, "error": "缺少 month 参数"}
    try:
        from weekly_api import export_monthly_markdown
        md = export_monthly_markdown(month)
        if md is None:
            return {"ok": False, "error": f"月报 {month} 不存在"}
        return {"ok": True, "markdown": md}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/weekly/summarize")
def weekly_summarize(week: str = "", force: bool = False):
    """AI 生成周报总结. 默认优先返回缓存(JSON→LifeOS回读), force=true 强制重新生成."""
    if not week:
        return {"ok": False, "error": "缺少 week 参数"}
    try:
        from weekly_api import summarize_weekly, get_cached_ai_summary
        s = summarize_weekly(week, force=force)
        if s is None:
            return {"ok": False, "error": f"周报 {week} 不存在或 AI 总结失败"}
        # 区分是否命中缓存(生成后已持久化, 二次读回判断)
        cached = get_cached_ai_summary("weekly", week)
        was_cached = (not force) and cached is not None and cached["summary"] == s
        at = (cached or {}).get("at", "")
        return {"ok": True, "summary": s, "cached": was_cached, "at": at}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/monthly/summarize")
def monthly_summarize(month: str = "", force: bool = False):
    """AI 生成月报总结. 默认优先返回缓存(JSON→LifeOS回读), force=true 强制重新生成."""
    if not month:
        return {"ok": False, "error": "缺少 month 参数"}
    try:
        from weekly_api import summarize_monthly, get_cached_ai_summary
        s = summarize_monthly(month, force=force)
        if s is None:
            return {"ok": False, "error": f"月报 {month} 不存在或 AI 总结失败"}
        cached = get_cached_ai_summary("monthly", month)
        was_cached = (not force) and cached is not None and cached["summary"] == s
        at = (cached or {}).get("at", "")
        return {"ok": True, "summary": s, "cached": was_cached, "at": at}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.post("/api/weekly/write-lifeos")
def weekly_write_lifeos(payload: dict | None = None):
    """把周报 AI 总结写入 LifeOS 周期笔记."""
    payload = payload or {}
    week = payload.get("week", "")
    if not week:
        return {"ok": False, "error": "缺少 week 参数"}
    try:
        from weekly_api import write_summary_to_lifeos
        return write_summary_to_lifeos("weekly", week)
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.post("/api/monthly/write-lifeos")
def monthly_write_lifeos(payload: dict | None = None):
    """把月报 AI 总结写入 LifeOS 周期笔记."""
    payload = payload or {}
    month = payload.get("month", "")
    if not month:
        return {"ok": False, "error": "缺少 month 参数"}
    try:
        from weekly_api import write_summary_to_lifeos
        return write_summary_to_lifeos("monthly", month)
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ── 季报 / 年报 API ──


@app.get("/api/quarterly/list")
def quarterly_list():
    """列出所有可聚合的季度."""
    try:
        from weekly_api import list_quarterly_reports
        return {"ok": True, "quarters": list_quarterly_reports()}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/quarterly/report")
def quarterly_report(quarter: str = ""):
    """获取某季度聚合报告."""
    if not quarter:
        return {"ok": False, "error": "缺少 quarter 参数 (如 2026-Q3)"}
    try:
        from weekly_api import get_quarterly_report
        r = get_quarterly_report(quarter)
        if r is None:
            return {"ok": False, "error": f"季报 {quarter} 不存在（需有对应月份数据）"}
        return {"ok": True, "report": r}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/quarterly/summarize")
def quarterly_summarize(quarter: str = "", force: bool = False):
    """AI 生成季报总结. 默认优先返回缓存(JSON→LifeOS回读), force=true 强制重新生成."""
    if not quarter:
        return {"ok": False, "error": "缺少 quarter 参数"}
    try:
        from weekly_api import summarize_quarterly, get_cached_ai_summary
        s = summarize_quarterly(quarter, force=force)
        if s is None:
            return {"ok": False, "error": f"季报 {quarter} 不存在或 AI 总结失败"}
        cached = get_cached_ai_summary("quarterly", quarter)
        was_cached = (not force) and cached is not None and cached["summary"] == s
        at = (cached or {}).get("at", "")
        return {"ok": True, "summary": s, "cached": was_cached, "at": at}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.post("/api/quarterly/write-lifeos")
def quarterly_write_lifeos(payload: dict | None = None):
    """把季报 AI 总结写入 LifeOS 周期笔记."""
    payload = payload or {}
    quarter = payload.get("quarter", "")
    if not quarter:
        return {"ok": False, "error": "缺少 quarter 参数"}
    try:
        from weekly_api import write_summary_to_lifeos
        return write_summary_to_lifeos("quarterly", quarter)
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/yearly/list")
def yearly_list():
    """列出所有可聚合的年度."""
    try:
        from weekly_api import list_yearly_reports
        return {"ok": True, "years": list_yearly_reports()}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/yearly/report")
def yearly_report(year: str = ""):
    """获取某年度聚合报告."""
    if not year:
        return {"ok": False, "error": "缺少 year 参数 (如 2026)"}
    try:
        from weekly_api import get_yearly_report
        r = get_yearly_report(year)
        if r is None:
            return {"ok": False, "error": f"年报 {year} 不存在（需有对应月份数据）"}
        return {"ok": True, "report": r}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/yearly/summarize")
def yearly_summarize(year: str = "", force: bool = False):
    """AI 生成年报总结. 默认优先返回缓存(JSON→LifeOS回读), force=true 强制重新生成."""
    if not year:
        return {"ok": False, "error": "缺少 year 参数"}
    try:
        from weekly_api import summarize_yearly, get_cached_ai_summary
        s = summarize_yearly(year, force=force)
        if s is None:
            return {"ok": False, "error": f"年报 {year} 不存在或 AI 总结失败"}
        cached = get_cached_ai_summary("yearly", year)
        was_cached = (not force) and cached is not None and cached["summary"] == s
        at = (cached or {}).get("at", "")
        return {"ok": True, "summary": s, "cached": was_cached, "at": at}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.post("/api/yearly/write-lifeos")
def yearly_write_lifeos(payload: dict | None = None):
    """把年报 AI 总结写入 LifeOS 周期笔记."""
    payload = payload or {}
    year = payload.get("year", "")
    if not year:
        return {"ok": False, "error": "缺少 year 参数"}
    try:
        from weekly_api import write_summary_to_lifeos
        return write_summary_to_lifeos("yearly", year)
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ── 工作周报 DOC 生成 ──

@app.get("/api/weekly/doc/weeks")
def weekly_doc_weeks():
    """列出可生成工作周报的周列表."""
    try:
        from weekly_report_doc import list_available_weeks
        weeks = list_available_weeks()
        return {"ok": True, "weeks": weeks}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.post("/api/weekly/doc/generate")
def weekly_doc_generate(payload: dict | None = None):
    """生成工作周报 Markdown 文件. payload: {week_start: 'YYYY-MM-DD'}"""
    import datetime as _dt
    payload = payload or {}
    week_start_str = payload.get("week_start", "")
    try:
        from weekly_report_doc import generate_md, _check_existing
        if week_start_str:
            try:
                week_start = _dt.datetime.strptime(week_start_str, "%Y-%m-%d").date()
            except Exception:
                return {"ok": False, "error": "week_start 格式应为 YYYY-MM-DD"}
        else:
            week_start = None  # 默认上周
        # 检查是否已有
        existing = _check_existing(week_start) if week_start else []
        result = generate_md(week_start)
        if result.get("ok"):
            result["existing"] = existing
        return result
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.post("/api/weekly/doc/preview")
def weekly_doc_preview(payload: dict | None = None):
    """预览工作周报数据 (不生成文件). payload: {week_start: 'YYYY-MM-DD'}"""
    import datetime as _dt
    from weekly_report_doc import _get_week_range, _analyze_week
    payload = payload or {}
    week_start_str = payload.get("week_start", "")
    try:
        if week_start_str:
            try:
                week_start = _dt.datetime.strptime(week_start_str, "%Y-%m-%d").date()
            except Exception:
                return {"ok": False, "error": "week_start 格式应为 YYYY-MM-DD"}
        else:
            week_start, week_end = _get_week_range()
        data = _analyze_week(week_start, week_start + _dt.timedelta(days=6))
        # 汇总每天分组计数
        summary = {}
        for day, msgs in data['daily'].items():
            group_counts = {}
            for m in msgs:
                for g in m['groups']:
                    group_counts[g] = group_counts.get(g, 0) + 1
            summary[day] = {
                'total': len(msgs),
                'groups': group_counts,
            }
        return {
            "ok": True,
            "week_start": week_start.strftime('%Y-%m-%d'),
            "week_end": (week_start + _dt.timedelta(days=6)).strftime('%Y-%m-%d'),
            "total_my_msgs": data['total_my'],
            "daily_summary": summary,
            "group_spans": {k: [v[0], v[1]] for k, v in data['group_spans'].items()},
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ── Archify 架构图查看器 ──

@app.get("/api/archify/view")
def archify_view(file: str = ""):
    """代理本地 archify HTML 文件, 通过 HTTP 访问 (绕过浏览器 file:// 限制)."""
    from fastapi.responses import FileResponse, HTMLResponse
    import urllib.parse
    from pathlib import Path
    if not file:
        return HTMLResponse("<h3>缺少 file 参数</h3>", status_code=400)
    # URL decode
    fp = Path(urllib.parse.unquote(file))
    if not fp.exists():
        return HTMLResponse(f"<h3>文件不存在</h3><p>{fp}</p>", status_code=404)
    if not fp.suffix.lower() in ('.html', '.htm'):
        return HTMLResponse("<h3>仅支持 HTML 文件</h3>", status_code=403)
    # 安全：仅允许用户目录下的文件
    try:
        fp.resolve().relative_to(Path.home().resolve())
    except ValueError:
        return HTMLResponse("<h3>仅允许访问用户目录下的文件</h3>", status_code=403)
    return FileResponse(str(fp), media_type="text/html; charset=utf-8")


@app.get("/api/archify/list")
def archify_list():
    """兼容旧调用 -> 委托给 /api/visuals/scan?type=archify"""
    return visuals_scan(type_filter="archify")


@app.get("/api/visuals/scan")
def visuals_scan(type_filter: str = ""):
    """动态扫描所有可视化资产 (archify/drawio/PNG/自建HTML报告).
    每次请求实时扫描磁盘, 新增/删除自动反映.

    可选 type_filter: archify | drawio | image | html-report | pdf
    """
    import os as _os
    import re as _re
    import time as _time

    exclude = {'node_modules','__pycache__','.git','.claude','Library/Caches',
               '.obsidian','.hermes','.Trash','Pictures','Movies','Music',
               '低码工作台','low-code','lowcode','__MACOSX'}
    search_roots = [
        _os.path.expanduser("~/Downloads/笔记/笔记/项目记录/赛迪/19. 五矿统建系统/1. 财务系统"),
        # 跨模块整体架构产出 (archify 出的全景图 / 单据链路 / 枢纽图) —— 必须单独加,
        # 否则它既不在 1. 财务系统 下, 也不在任何其他根里, 新增图会"一张都看不到"
        _os.path.expanduser("~/Downloads/笔记/笔记/项目记录/赛迪/19. 五矿统建系统/整体架构"),
        _os.path.expanduser("~/Downloads/我的项目/2026 年 1 月 7 日集团统建项目/财务系统"),
        _os.path.expanduser("~/Downloads/我的项目/2026 年 1 月 7 日集团统建项目/00_应用架构图导航"),
        _os.path.expanduser("~/Downloads/project/mine/personal-workbench/docs"),
        _os.path.expanduser("~/Downloads/笔记/笔记/wiki/synthesis"),
        _os.path.expanduser("~/Downloads/笔记/笔记/wiki/output"),
    ]

    raw = []
    for root in search_roots:
        if not _os.path.isdir(root): continue
        for dirpath, dirnames, filenames in _os.walk(root):
            # archify 工作目录 .archify/ 平时整棵跳过 (里面全是 candidate.json/收据等中间产物),
            # 但其中的 <code>-func / <code>-flow 子目录放的是**最终产物** —— 必须放行,
            # 否则就会出现「批量生成的几十张应用图, 可视化中心一张都看不到」。
            _base = _os.path.basename(dirpath)
            if _base == '.archify':
                dirnames[:] = [d for d in dirnames
                               if d.endswith('-func') or d.endswith('-flow')]
                continue
            if _base.endswith('-func') or _base.endswith('-flow'):
                dirnames[:] = []
            else:
                # .archify 是点开头目录, 常规规则会连带它整棵剪掉;
                # 这里单独放行, 由下一层的 .archify 分支再筛出 *-func / *-flow
                dirnames[:] = [d for d in dirnames
                               if (d not in exclude and not d.startswith('.'))
                               or d == '.archify']
            for fname in filenames:
                ext = _os.path.splitext(fname)[1].lower()
                fp = _os.path.join(dirpath, fname)

                if ext == '.drawio':
                    title = fname.replace('.drawio','')
                    raw.append({'path': fp, 'title': title, 'kind': 'drawio', 'size_kb': round(_os.path.getsize(fp)/1024,1)})

                elif ext in ('.png','.svg'):
                    if not any(kw in fname for kw in ['架构','流程','状态','模块','系统','集成','CQRS','依赖','层级','数据流','凭证','引擎','布局','整体','业务','入口','全景','导航']):
                        continue
                    title = fname.replace('.drawio.png','').replace('.png','').replace('.svg','')
                    raw.append({'path': fp, 'title': title, 'kind': 'image', 'size_kb': round(_os.path.getsize(fp)/1024,1)})

                elif ext == '.pdf':
                    title = fname.replace('.pdf','')
                    raw.append({'path': fp, 'title': title, 'kind': 'pdf', 'size_kb': round(_os.path.getsize(fp)/1024,1)})

                elif ext in ('.html','.htm'):
                    try:
                        with open(fp, 'r', encoding='utf-8', errors='ignore') as fh:
                            head = fh.read(3000)
                            tm = _re.search(r'<title>([^<]+)</title>', head)
                            title = tm.group(1).replace(' Diagram','').strip() if tm else fname.replace('.html','')
                            if 'archify' in head.lower():
                                if '_v2.16-backup' in fname:
                                    continue
                                kind = 'archify'
                            elif '<!DOCTYPE html>' in head[:50].upper():
                                kind = 'html-report'
                            else:
                                continue  # skip unknown HTML
                            raw.append({'path': fp, 'title': title, 'kind': kind, 'size_kb': round(_os.path.getsize(fp)/1024,1)})
                    except Exception:
                        pass

    # 过滤类型
    if type_filter:
        raw = [f for f in raw if f['kind'] == type_filter]

    # 分组: project -> module -> [files grouped by title base]
    groups = {}
    for f in raw:
        p = f['path']
        if '19. 五矿统建系统' in p or '集团统建项目' in p:
            proj = '五矿统建 · 财务系统'
            m = _re.search(r'财务系统/(\d+\.?\s*\S+?)/', p)
            module = m.group(1) if m else ''
            if '00_架构图导航' in p: module = '00-架构图总导航'
            elif '00_应用架构图导航' in p: module = '00-应用架构总入口'
            elif '/整体架构/' in p: module = '0-整体架构（跨域枢纽）'
            if not module:
                # 根目录文件归入 '根目录'
                module = '根目录 & 导航页'
        elif 'personal-workbench' in p or '轻推监控' in p:
            proj = '个人工作台'
            module = ''
        elif 'wiki' in p:
            proj = '知识库'
            module = ''
        else:
            proj = '其他'
            module = ''
        groups.setdefault(proj, {}).setdefault(module, []).append(f)

    # 模块内按 title base 去重 (同名 drawio + PNG + archify 关联到同一行)
    from urllib.parse import quote
    from collections import defaultdict
    result = []
    type_total = defaultdict(int)
    proj_order = ['五矿统建 · 财务系统', '个人工作台', '知识库']
    for proj_name in proj_order:
        if proj_name not in groups: continue
        mods = groups[proj_name]
        proj_modules = []
        proj_total = 0
        for mod_name in sorted(mods.keys()):
            mod_files = mods[mod_name]
            # 按 title 聚合 (同一主题的不同格式 → 一行)
            by_title = defaultdict(list)
            for f in mod_files:
                base = f['title']
                # 清理常见前缀, 归一化 title base
                base = _re.sub(r'^(1-|2-|3-|4-|应付报账_|总账_|应收_|共享运营_|会计引擎_)', '', base)
                by_title[base].append(f)

            items = []
            for base, assets in sorted(by_title.items()):
                # 主显示名用第一个资产的 title
                display = min(assets, key=lambda x: len(x['title']))['title']
                kinds = {}
                for a in assets:
                    k = a['kind']
                    if k == 'archify':
                        kinds['archify_url'] = f'/api/archify/view?file={quote(a["path"])}'
                        kinds['archify_size'] = a['size_kb']
                    elif k == 'drawio':
                        kinds['drawio_path'] = a['path']
                    elif k == 'image':
                        kinds['image_url'] = f'/api/archify/view?file={quote(a["path"])}'
                    elif k in ('html-report','pdf'):
                        kinds[f'{k}_url'] = f'/api/archify/view?file={quote(a["path"])}'
                    else:
                        kinds['view_url'] = f'/api/archify/view?file={quote(a["path"])}'
                    type_total[k] += 1
                items.append({'title': display, **kinds})

            proj_modules.append({'name': mod_name, 'items': items, 'count': len(items)})
            proj_total += len(items)
        result.append({'name': proj_name, 'modules': proj_modules, 'total': proj_total})

    return {"ok": True, "projects": result, "total": len(raw), "types": dict(type_total)}


# ── 日报 ──


# ── 日报 ──

@app.get("/api/daily/dates")
def daily_dates():
    """返回有日报数据的日期列表, 供日历打点."""
    try:
        from weekly_api import list_daily_dates
        dates = list_daily_dates()
        return {"ok": True, "dates": dates}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/daily/report")
def daily_report(date: str = ""):
    """返回某天日报 -- LifeOS 文件优先, 事件聚合兜底."""
    if not date:
        import time
        date = time.strftime("%Y-%m-%d")
    try:
        from weekly_api import get_daily_report
        report = get_daily_report(date)
        report["ok"] = True
        return report
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ── 轻推消息沉淀 ──

@app.get("/api/sediment/list")
def sediment_list():
    """列出已有沉淀文件."""
    from pathlib import Path
    sed_dir = Path.home() / "Downloads/笔记/笔记/项目记录/赛迪/19. 五矿统建系统/消息沉淀"
    if not sed_dir.exists():
        return {"ok": True, "files": []}
    files = []
    for f in sorted(sed_dir.glob("*_财务系统消息沉淀.md"), reverse=True):
        date_str = f.stem.replace("_财务系统消息沉淀", "")
        files.append({"date": date_str, "filename": f.name, "size": f.stat().st_size})
    return {"ok": True, "files": files}


@app.get("/api/sediment/get")
def sediment_get(date: str):
    """获取某天沉淀内容."""
    from pathlib import Path
    sed_dir = Path.home() / "Downloads/笔记/笔记/项目记录/赛迪/19. 五矿统建系统/消息沉淀"
    filepath = sed_dir / f"{date}_财务系统消息沉淀.md"
    if not filepath.exists():
        return {"ok": False, "error": "文件不存在"}
    return {"ok": True, "date": date, "content": filepath.read_text(encoding="utf-8")}


@app.post("/api/sediment/run")
def sediment_run(payload: dict | None = None):
    """手动触发沉淀生成. payload: {date: 'YYYY-MM-DD'}."""
    import subprocess as _sp
    payload = payload or {}
    date = payload.get("date", "")
    pw_dir = Path(__file__).parent
    cmd = ["python3", "qingtui_sediment.py"]
    if date:
        cmd.append(date)
    try:
        r = _sp.run(cmd, capture_output=True, text=True, timeout=180, cwd=str(pw_dir))
        return {"ok": r.returncode == 0, "stdout": r.stdout[-2000:], "stderr": r.stderr[-500:]}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/sediment/data")
def sediment_data(date: str):
    """返回某天沉淀的结构化 JSON 数据 (含消息全文/群名/发送人/统计)."""
    from pathlib import Path
    import json as _json
    sed_dir = Path.home() / "Downloads/笔记/笔记/项目记录/赛迪/19. 五矿统建系统/消息沉淀"
    json_path = sed_dir / f"{date}_财务系统消息沉淀.json"
    if json_path.exists():
        return _json.loads(json_path.read_text(encoding="utf-8"))
    # JSON 不存在则尝试从 MD 文件返回纯文本
    md_path = sed_dir / f"{date}_财务系统消息沉淀.md"
    if md_path.exists():
        return {"date": date, "ai_summary": md_path.read_text(encoding="utf-8"), "messages": [], "stats": {}}
    return {"ok": False, "error": "文件不存在"}


# ── 统建架构文档站 ──────────────────────────────────────────────

def _docsite_stats() -> dict:
    """扫描 dist 统计页数 / 文件数 / 体积 / 最近构建时间。"""
    if not DOCSITE_DIST.is_dir():
        return {"built": False, "pages": 0, "files": 0, "size": 0, "built_at": None}
    pages = files = size = 0
    newest = 0.0
    for dirpath, _dirs, filenames in os.walk(DOCSITE_DIST):
        for name in filenames:
            try:
                st = os.stat(os.path.join(dirpath, name))
            except OSError:
                continue
            files += 1
            size += st.st_size
            newest = max(newest, st.st_mtime)
            if name.endswith(".html"):
                pages += 1
    return {
        "built": True, "pages": pages, "files": files, "size": size,
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(newest)) if newest else None,
    }


@app.get("/api/docsite/info")
def docsite_info():
    """文档站状态: 页数 / 体积 / 构建时间 / 访问地址。"""
    return {
        "ok": True,
        "url": DOCSITE_URL,
        "root": str(DOCSITE_ROOT),
        "root_exists": DOCSITE_ROOT.is_dir(),
        **_docsite_stats(),
    }


def _site_page_url(rel: str) -> str:
    """dist 内相对路径 → 站点 URL（cleanUrls=false，保留 .html）"""
    rel = rel.replace(os.sep, "/")
    if rel == "index.html":
        return DOCSITE_URL
    if rel.endswith("/index.html"):
        return DOCSITE_URL + rel[: -len("index.html")]
    return DOCSITE_URL + rel


@app.get("/api/docsite/diagrams")
def docsite_diagrams():
    """文档站里嵌入的 archify 图清单。

    每张返回: 标题 / 体积 / 独立打开链接 / 内嵌链接 / 引用了它的站点页面。
    「重建站点」按钮会重生成 dist，所以这里实时扫 dist，不缓存。
    """
    from urllib.parse import quote

    dia_dir = DOCSITE_DIST / "diagrams"
    if not dia_dir.is_dir():
        return {"ok": True, "diagrams": [], "note": "dist/diagrams 不存在，先构建站点"}

    files = sorted(f for f in dia_dir.glob("*.html") if "_v2.16-backup" not in f.name)

    # 反查: 哪几个站点页面引用了这张图（扫 dist 里除 diagrams 外的 html）
    pages: dict[str, list[str]] = {}
    for html in DOCSITE_DIST.rglob("*.html"):
        if html.parent == dia_dir:
            continue
        try:
            txt = html.read_text(encoding="utf-8", errors="ignore")
        except Exception:                                # noqa: BLE001
            continue
        for f in files:
            if f.name in txt:
                pages.setdefault(f.name, []).append(_site_page_url(str(html.relative_to(DOCSITE_DIST))))

    out = []
    for f in files:
        title = f.stem
        try:
            head = f.read_text(encoding="utf-8", errors="ignore")[:4000]
            m = re.search(r"<title>([^<]+)</title>", head)
            if m:
                title = m.group(1).strip()
        except Exception:                                # noqa: BLE001
            pass
        raw = f"{DOCSITE_URL}diagrams/{quote(f.name)}"
        out.append({
            "name": f.stem,
            "title": title,
            "size_kb": round(f.stat().st_size / 1024, 1),
            "site_url": raw,                              # 独立打开（完整交互，带工具栏）
            "embed_url": f"{raw}?embed=1&theme=light",    # iframe 内嵌（只留图面）
            "pages": sorted(set(pages.get(f.name, [])))[:3],
        })
    return {"ok": True, "diagrams": out, "total": len(out)}


@app.post("/api/docsite/build")
def docsite_build(payload: dict | None = None):
    """重建文档站: gen_docs.py (数据→Markdown) 再 vitepress build。

    payload: {"gen_only": true} 只跑生成器, 不构建站点。
    """
    payload = payload or {}
    if not DOCSITE_ROOT.is_dir():
        return {"ok": False, "error": f"站点目录不存在: {DOCSITE_ROOT}"}

    node = shutil.which("node") or "/usr/local/bin/node"
    steps = [["python3", "gen_docs.py"]]
    if not payload.get("gen_only"):
        steps.append([node, "./node_modules/vitepress/bin/vitepress.js", "build", "docs"])

    logs = []
    for cmd in steps:
        try:
            r = subprocess.run(cmd, cwd=str(DOCSITE_ROOT),
                               capture_output=True, text=True, timeout=900)
        except Exception as e:                       # noqa: BLE001
            return {"ok": False, "logs": logs, "error": f"{cmd[0]}: {e}", **_docsite_stats()}
        tail = ((r.stdout or "") + (r.stderr or ""))[-1500:]
        logs.append({"step": " ".join(cmd), "code": r.returncode, "tail": tail})
        if r.returncode != 0:
            return {"ok": False, "logs": logs, **_docsite_stats()}
    return {"ok": True, "logs": logs, **_docsite_stats()}


# ─────────────────────────────────────────────────────────────
# 服务静态站点: 把 services 里 kind=static 的产物目录 (已构建的文档站)
# 直接挂到 /site/<service_id>/。**零进程, 不用起 dev server** ——
# "我只想看某个项目的文档站" 这句话对应的就是这条路。
# 必须先于下面的 "/" 挂载注册。
# ─────────────────────────────────────────────────────────────
from fastapi.responses import FileResponse as _FileResponse, RedirectResponse as _Redirect


def _static_site_root(sid: str):
    """返回 (root: Path, svc: dict) 或 (None, None)"""
    try:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    except Exception:
        return None, None
    svc, _pr = _find_service_any(cfg, sid)
    if not svc or svc.get("kind") != "static":
        return None, None
    root = Path(svc.get("staticDir") or "")
    return (root if root.is_dir() else None), svc


def _json_404(msg: str):
    from fastapi.responses import JSONResponse
    return JSONResponse({"ok": False, "error": msg}, status_code=404)


# 很多站点 (如 VitePress 未设 base) 构建出的资源路径是根绝对路径 (/assets/x.js,
# /guide/x)。挂在 /site/<sid>/ 下时这些路径会打到工作台根目录 -> CSS/JS 全 404,
# 页面"看起来有内容"但无样式。这里在出 HTML 时把根绝对路径重写为带挂载前缀,
# 从而不用改被挂载站点自己的构建配置。
_ABS_REF_RE = re.compile(r'(href|src|poster|data-src|srcset)="/(?!/)')
_ABS_CSS_RE = re.compile(r'url\(/(?!/)')


def _rewrite_root_paths(html: str, sid: str) -> tuple:
    """把根绝对路径重写成 /site/<sid>/... ; 返回 (新html, 改写次数)"""
    pre = "/site/%s/" % sid
    n = [0]

    def _sub(m):
        n[0] += 1
        return '%s="%s' % (m.group(1), pre)

    html = _ABS_REF_RE.sub(_sub, html)

    def _subcss(m):
        n[0] += 1
        return "url(%s" % pre

    html = _ABS_CSS_RE.sub(_subcss, html)
    return html, n[0]


@app.get("/site/{sid}", include_in_schema=False)
def service_site_root(sid: str):
    return _Redirect(url=f"/site/{sid}/")


@app.get("/site/{sid}/{rel:path}", include_in_schema=False)
def service_site_file(sid: str, rel: str = ""):
    root, svc = _static_site_root(sid)
    if root is None:
        return _json_404("未找到静态站服务 %s (仅 kind=static 的服务可挂载)" % sid)
    rel = (rel or "").lstrip("/")
    root = root.resolve()

    def _safe(p: Path):
        """越出 root 一律拒绝"""
        try:
            p.resolve().relative_to(root)
            return p
        except ValueError:
            return None

    # 候选顺序: 精确文件 -> cleanUrls 无扩展名补 .html -> 目录 index.html
    cands = [root / rel] if rel else [root / "index.html"]
    if rel and not rel.endswith(".html"):
        cands.append(root / (rel + ".html"))
        cands.append(root / rel / "index.html")

    hit = None
    for cand in cands:
        safe = _safe(cand)
        if safe is None:
            return _json_404("非法路径")
        if safe.is_file():
            hit = safe
            break

    if hit is None:
        # 没找到: 优先返回站点自带的 404.html (VitePress 风格)
        for name in ("404.html", "index.html"):
            c = root / name
            if c.is_file():
                return _html_or_file(c, sid, status_code=404)
        return _json_404("文件不存在: %s" % rel)

    return _html_or_file(hit, sid)


def _html_or_file(path: Path, sid: str, status_code: int = 200):
    """HTML 出站前重写根绝对路径 (修 base 不匹配), 其他文件直接 FileResponse"""
    if path.suffix.lower() not in (".html", ".htm"):
        return _FileResponse(str(path), status_code=status_code)
    try:
        html = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return _FileResponse(str(path), status_code=status_code)
    html, n = _rewrite_root_paths(html, sid)
    from fastapi.responses import HTMLResponse
    return HTMLResponse(html, status_code=status_code,
                        headers={"X-Site-Rewrites": str(n)})


@app.get("/api/services/summary")
def services_summary():
    """服务总览: 按 kind 分组计数 + 运行中的服务清单"""
    data = list_services()
    svcs = data["services"]
    by_kind = {}
    for s in svcs:
        by_kind[s["kind"]] = by_kind.get(s["kind"], 0) + 1
    static_inline = [s for s in svcs if s["kind"] == "static" and s.get("mountMode") == "inline"]
    return {
        "ok": True,
        "total": data["total"],
        "running": data["running"],
        "by_kind": by_kind,
        "staticInline": len(static_inline),
        "staticPort": sum(1 for s in svcs if s["kind"] == "static" and s.get("mountMode") == "port"),
        "running_list": [
            {"id": s["id"], "name": s["name"], "projectName": s["projectName"],
             "kind": s["kind"], "port": s["port"], "url": s.get("openTarget") or s["url"]}
            for s in svcs if s["active"]
        ],
    }


@app.get("/api/services/scan")
def services_scan(only: str = ""):
    """扫描各项目磁盘上的真实入口, 对比已登记配置, 找出"漏登/失效"。

    为什么要扫描: 现在项目基本都是 pnpm / monorepo, 一个仓库里有多个子包、
    多个入口 (apps/web、apps/api、packages/main ...), 手写 services 一定漏。
    扫描器按 workspace glob 展开子包, 逐个识别 dev/serve 入口、端口、构建产物,
    并自动判定静态站该用零进程还是独立端口挂载。

    `only` 可传项目 id, 只扫那一个 (全量扫描要遍历磁盘, 会慢一点)。
    """
    try:
        import service_scanner as ss
    except Exception as e:
        return {"ok": False, "error": "扫描器不可用: %s" % e}
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    used: set = set()
    projects, summary = [], {"missing": 0, "stale": 0, "scanned": 0, "notes": 0}
    for cat in cfg.get("categories", []):
        for p in cat.get("projects", []):
            if only and p.get("id") != only:
                continue
            root = _resolve(p.get("path", ""))
            if not root.is_dir():
                projects.append({"id": p["id"], "name": p.get("name", ""),
                                 "exists": False, "missing": [], "stale": [], "notes": []})
                continue
            sc = ss.scan_project(root, p["id"], p.get("name", ""), used)
            dd = ss.diff_against_config(sc, cfg)
            projects.append({
                "id": p["id"], "name": p.get("name", ""), "exists": True,
                "layout": sc["layout"],
                "packageManager": sc["packageManager"]["name"],
                "isMonorepo": sc["isMonorepo"],
                "rootScripts": sc["rootScripts"],
                "packages": [{"rel": k["rel"], "name": k["name"], "role": k["role"],
                              "framework": k["framework"], "scripts": k["scripts"],
                              "depsInstalled": k.get("depsInstalled", True),
                              "installCmd": k.get("installCmd", ""),
                              "oneshots": k.get("oneshots", [])}
                             for k in sc["packages"]],
                "missing": dd["missing"], "stale": dd["stale"],
                "notes": sc["notes"],
            })
            summary["missing"] += len(dd["missing"])
            summary["stale"] += len(dd["stale"])
            summary["scanned"] += len(sc["services"])
            summary["notes"] += len(sc["notes"])
    return {"ok": True, "summary": summary, "projects": projects}


@app.post("/api/services/apply")
def services_apply(payload: dict):
    """把扫描出的候选服务写进 apps.json。

    只做追加: 已登记的 id / 目录不动, 不删除任何东西。写前先备份,
    写后立刻回读校验 —— 保存与读取必须一致。
    """
    pid = (payload or {}).get("projectId", "")
    items = (payload or {}).get("services") or []
    if not pid or not items:
        return {"ok": False, "error": "需要 projectId 与 services"}
    try:
        import service_scanner as ss      # 只为 free_port(): 静态站要一个空闲端口
    except Exception:
        ss = None
    with _lock:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
        target = None
        for cat in cfg.get("categories", []):
            for p in cat.get("projects", []):
                if p.get("id") == pid:
                    target = p
        if target is None:
            return {"ok": False, "error": "未找到项目 %s" % pid}
        target.setdefault("services", [])
        exist_ids = {s.get("id") for s in target["services"]}
        exist_dirs = {(s.get("dir") or s.get("staticDir") or "").strip("/")
                      for s in target["services"]}
        added, skipped = [], []
        for it in items:
            sid = it.get("id") or ""
            d = (it.get("runDir") or it.get("staticDir") or "").strip("/")
            if not sid:
                skipped.append({"reason": "缺少 id", "item": it})
                continue
            if sid in exist_ids or d in exist_dirs:
                skipped.append({"reason": "已登记", "id": sid})
                continue
            svc = {"id": sid, "name": it.get("name") or sid, "kind": it.get("kind") or "web",
                   "desc": it.get("desc") or "扫描发现: %s" % (it.get("script")
                                                              or it.get("staticDir") or ""),
                   "group": it.get("group") or ""}
            if it.get("hints"):
                # 把"起来了也白起"的坑写进配置, 卡片上就能看到
                svc["note"] = " / ".join(it["hints"])
            if it.get("kind") == "static":
                svc["staticDir"] = it.get("staticDir") or it.get("runDir")
                if it.get("mountMode") == "port":
                    # 独立端口模式必须给一个空闲端口, 否则启动会失败
                    if ss is None:
                        return {"ok": False, "error": "扫描器不可用, 无法分配静态站端口"}
                    svc["servePort"] = int(it.get("servePort") or ss.free_port())
            else:
                svc["dir"] = it.get("runDir") or "."
                if it.get("port"):
                    svc["port"] = int(it["port"])
                if it.get("cmd"):
                    svc["cmd"] = it["cmd"]
            target["services"].append(svc)
            exist_ids.add(sid)
            exist_dirs.add(d)
            added.append(svc)
        # 备份后写回
        bak = CONFIG.with_suffix(".json.bak")
        bak.write_text(CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
        CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        # 回读校验
        back = json.loads(CONFIG.read_text(encoding="utf-8"))
        ok = any(p.get("id") == pid for cat in back.get("categories", [])
                 for p in cat.get("projects", []))
        if not ok:
            CONFIG.write_text(bak.read_text(encoding="utf-8"), encoding="utf-8")
            return {"ok": False, "error": "写回校验失败, 已回滚"}
    return {"ok": True, "added": added, "skipped": skipped,
            "msg": "已登记 %d 个服务%s" % (len(added),
                                        (", 跳过 %d 个" % len(skipped)) if skipped else "")}


# ── agent-autoloop 中台（自动化中台） ──────────────────────────────
# 它自己没有网页。官方 SKILL.md 的原话是:「这里没有网页。用户想要一个页面看
# 全局, 就替他写一个: 读 GET /v1/state, 密钥是 config.json 的 owner」。所以这里
# 只做代理 —— owner 密钥(能回答卡片、能停轮次)留在后端, 不进浏览器。
AUTOLOOP_HOME = HOME / ".agent-autoloop"
AUTOLOOP_CONFIG = AUTOLOOP_HOME / "config.json"
AUTOLOOP_PROGRAM = HOME / ".local" / "bin" / "agent-autoloop"


def _autoloop_cfg() -> dict:
    try:
        return json.loads(AUTOLOOP_CONFIG.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _hub_call(method: str, path: str, payload=None, timeout: float = 8.0):
    """调中台的口子, 返回 (数据, 错误)。

    ★ 用 http.client, 不用 urllib: urllib 走全局 opener + 系统代理链(macOS
      _scproxy), 长跑进程里会被深信服云桌面的 dvc-manageproxy 污染 —— 对
      127.0.0.1 的调用永远不该经过代理。理由与 _http_ok 相同。
    """
    cfg = _autoloop_cfg()
    if not cfg:
        return None, "本机没装 agent-autoloop(找不到 ~/.agent-autoloop/config.json)"
    parts = urllib.parse.urlsplit(cfg.get("url") or "http://127.0.0.1:3350")
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"authorization": "Bearer " + str(cfg.get("owner") or ""),
               "accept": "application/json"}
    if body is not None:
        headers["content-type"] = "application/json"
    conn = http.client.HTTPConnection(parts.hostname or "127.0.0.1",
                                      parts.port or 3350, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        code = resp.status
    except Exception as exc:
        return None, "连不上中台(%s): %s" % (cfg.get("url"), exc)
    finally:
        conn.close()
    try:
        data = json.loads(raw.decode("utf-8") or "{}")
    except Exception:
        data = {"error": raw.decode("utf-8", "ignore")[:300]}
    if code >= 400:
        return None, str(data.get("error") or ("HTTP %d" % code))
    return data, None


def _local_only(request):
    """CORS 是全开的(*), 任何网页都能 POST 到本机 8899。

    回答卡片、停规则这些是写操作, 只接受本机页面: Origin 要么没有(命令行
    直接 curl), 要么 host 是 127.0.0.1 / localhost / ::1。
    """
    origin = request.headers.get("origin") or ""
    if not origin:
        return None
    try:
        host = urllib.parse.urlsplit(origin).hostname or ""
    except Exception:
        host = ""
    if host in ("127.0.0.1", "localhost", "::1"):
        return None
    return {"ok": False, "error": "这类操作只接受本机页面发起的请求"}


@app.get("/api/autoloop/state")
def autoloop_state():
    """中台总览: 等你决定的卡片 / 在跑与排队 / 最近轮次 / 规则 / 在线 Agent / 用量。

    直接透传 /v1/state 原样结构 —— 页面和 `agent-autoloop status --json` 看的是
    同一份数据, 不另造一套口径。
    """
    data, err = _hub_call("GET", "/v1/state")
    if err:
        return {"ok": False, "error": err, "installed": bool(_autoloop_cfg())}
    return {"ok": True, "state": data}


@app.post("/api/autoloop/answer")
def autoloop_answer(payload: dict, request: Request):
    """在页面上直接回答卡片。payload: {card: 卡片号, choice: 选项下标(从 0 数)}"""
    blocked = _local_only(request)
    if blocked:
        return blocked
    body = payload or {}
    try:
        card = int(body.get("card") or 0)
    except Exception:
        card = 0
    choice = body.get("choice")
    if not card or not isinstance(choice, int) or isinstance(choice, bool):
        return {"ok": False, "error": "要 card(卡片号) 和 choice(整数下标)"}
    data, err = _hub_call("POST", "/v1/cards/%d/answer" % card, {"choice": choice})
    if err:
        return {"ok": False, "error": err}
    return {"ok": True, "changed": bool(data.get("changed")),
            "msg": "已回答, Agent 会接着干" if data.get("changed") else "这张卡片已经处理过了"}


@app.post("/api/autoloop/resolve")
def autoloop_resolve(payload: dict, request: Request):
    """给一张卡片写上处理结果并结案。payload: {card, reason}"""
    blocked = _local_only(request)
    if blocked:
        return blocked
    body = payload or {}
    try:
        card = int(body.get("card") or 0)
    except Exception:
        card = 0
    reason = str(body.get("reason") or "").strip()
    if not card or not reason:
        return {"ok": False, "error": "要 card 和 reason(一句处理结果)"}
    data, err = _hub_call("POST", "/v1/cards/%d/resolve" % card, {"reason": reason[:1000]})
    if err:
        return {"ok": False, "error": err}
    return {"ok": True, "changed": bool(data.get("changed")), "msg": "已结案"}


@app.post("/api/autoloop/rule")
def autoloop_rule(payload: dict, request: Request):
    """规则控制。payload: {name: 规则名, action: pause|resume|run}"""
    blocked = _local_only(request)
    if blocked:
        return blocked
    body = payload or {}
    name = str(body.get("name") or "").strip()
    action = str(body.get("action") or "").strip()
    if not name or action not in ("pause", "resume", "run"):
        return {"ok": False, "error": "要 name 和 action(pause/resume/run)"}
    data, err = _hub_call(
        "POST", "/v1/rules/%s/%s" % (urllib.parse.quote(name, safe=""), action), {})
    if err:
        return {"ok": False, "error": err}
    label = {"pause": "已暂停", "resume": "已恢复", "run": "已派这一轮"}[action]
    return {"ok": True, "changed": bool(data.get("changed", True)), "msg": label}


@app.get("/api/autoloop/doctor")
def autoloop_doctor():
    """跑一次 agent-autoloop doctor(约 1-3 秒), 给页面做体检用。"""
    if not AUTOLOOP_PROGRAM.exists():
        return {"ok": False, "error": "找不到 agent-autoloop 命令(%s)" % AUTOLOOP_PROGRAM}
    try:
        r = subprocess.run([str(AUTOLOOP_PROGRAM), "doctor"], capture_output=True,
                           text=True, timeout=40)
    except Exception as exc:
        return {"ok": False, "error": "doctor 跑不起来: %s" % exc}
    return {"ok": r.returncode == 0, "output": (r.stdout or "") + (r.stderr or ""),
            "version": _autoloop_version()}


def _autoloop_version() -> str:
    try:
        r = subprocess.run([str(AUTOLOOP_PROGRAM), "--version"], capture_output=True,
                           text=True, timeout=15)
        return (r.stdout or "").strip() or (r.stderr or "").strip()
    except Exception:
        return ""


# ── 找人通讯录（从轻推消息记录挖「这类问题该找谁」） ────────────────
# 数据由 backend/contacts_build.py 从轻推本地库（只读）生成，
# 这里只读 index.json + overrides.json（人工校准，重算不会丢）。
CONTACTS_DIR = ROOT / "contacts"
CONTACTS_INDEX = CONTACTS_DIR / "contacts_index.json"
CONTACTS_OVERRIDES = CONTACTS_DIR / "contacts_overrides.json"


def _contacts_load_overrides() -> dict:
    try:
        d = json.loads(CONTACTS_OVERRIDES.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _contacts_apply(doc: dict, ov: dict) -> dict:
    """把人工校准应用到生成物上：置顶 / 隐藏 / 备注。重算后依然生效。"""
    cats = {c["id"]: c for c in doc.get("categories", [])}
    for cid, o in (ov.get("categories") or {}).items():
        c = cats.get(cid)
        if not c or not isinstance(o, dict):
            continue
        hide = {str(x).strip() for x in (o.get("hide") or [])}
        pin = [str(x).strip() for x in (o.get("pin") or [])]
        notes = o.get("notes") or {}
        people = []
        for p in c["people"]:
            if p["name"] in hide or p["account_id"] in hide:
                continue
            p = dict(p)
            if p["name"] in notes:
                p["note"] = notes[p["name"]]
            if p["name"] in pin or p["account_id"] in pin:
                p["pinned"] = True
            people.append(p)
        order = {n: i for i, n in enumerate(pin)}
        people.sort(key=lambda p: (0 if p.get("pinned") else 1,
                                   order.get(p["name"], 999) if p.get("pinned") else 0,
                                   -p["score"]))
        c = dict(c)
        c["people"] = people
        c["people_total"] = len(people)
        c["pinned_count"] = sum(1 for p in people if p.get("pinned"))
        cats[cid] = c
    doc = dict(doc)
    doc["categories"] = [cats[c["id"]] for c in doc.get("categories", []) if c["id"] in cats]
    doc["overrides"] = ov
    return doc


@app.get("/api/contacts")
def contacts_index():
    """找人通讯录全文（分类 + 每类排序后的人 + 证据 + 人索引）。"""
    if not CONTACTS_INDEX.exists():
        return {"ok": False, "error": "还没生成通讯录，先跑 backend/contacts_build.py",
                "generated": False}
    try:
        doc = json.loads(CONTACTS_INDEX.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": False, "error": "读不出 contacts_index.json: %s" % exc}
    doc = _contacts_apply(doc, _contacts_load_overrides())
    # 回测结果（contacts_backtest.py 写的），页面底部用来交代「这页能信到什么程度」
    try:
        bt = json.loads((CONTACTS_DIR / "contacts_backtest.json").read_text(encoding="utf-8"))
        if isinstance(bt, dict):
            doc["backtest"] = bt
    except Exception:
        pass
    doc["ok"] = True
    return doc


def _contacts_score(query: str, cat: dict) -> float:
    """输入一句问题描述 → 给每个分类打分（命中的词越长越准）。

    纯英文/数字词必须带词边界 —— 否则 "uat" 会在 "situation"、"ai" 会在
    "detail" 里命中。算法与 backend/contacts_backtest.py 的 cat_score 一致。
    """
    q = (query or "").lower().strip()
    if not q:
        return 0.0
    score = 0.0
    for w in cat.get("words", []):
        wl = (w or "").lower()
        if not wl:
            continue
        if wl.isascii() and wl.isalnum():
            if re.search(r"(?<![a-z0-9])" + re.escape(wl) + r"(?![a-z0-9])", q):
                score += 3.0 + min(len(w), 6) * 0.5
        elif wl in q:
            score += 3.0 + min(len(w), 6) * 0.5
    for g in cat.get("groups", []):
        if g.lower() in q:
            score += 5.0 + min(len(g), 6) * 0.5
    return score


@app.get("/api/contacts/search")
def contacts_search(q: str = ""):
    """页面上「描述一下你的问题」用：先定分类，再给这一类的人。"""
    data = contacts_index()
    if not data.get("ok"):
        return data
    scored = []
    for c in data["categories"]:
        s = _contacts_score(q, c)
        if s > 0:
            scored.append((s, c))
    scored.sort(key=lambda x: -x[0])
    hits = [{"score": round(s, 1), "id": c["id"], "name": c["name"], "emoji": c["emoji"],
             "level": c["level"], "note": c["note"], "people": c["people"][:8],
             "people_total": c["people_total"]} for s, c in scored[:3]]
    # 没有命中就退回「按最近互动排的活跃人」——有共同群、最近说过话的
    if not hits:
        merged = {}
        for c in data["categories"]:
            for p in c["people"][:5]:
                m = merged.setdefault(p["account_id"], dict(p, hit_cats=[]))
                m["hit_cats"].append({"name": c["name"], "score": p["score"]})
        top = sorted(merged.values(), key=lambda x: (x.get("days_ago") is None, -x["score"]))[:8]
        return {"ok": True, "query": q, "hits": [], "fallback": top,
                "hint": "没命中具体分类，下面是各类里综合分最高的人"}
    return {"ok": True, "query": q, "hits": hits}


@app.post("/api/contacts/override")
def contacts_override(payload: dict, request: Request):
    """人工校准：置顶 / 隐藏 / 写备注。重算通讯录不会丢掉这些。"""
    bad = _local_only(request)
    if bad:
        return bad
    cat = str(payload.get("category") or "").strip()
    name = str(payload.get("name") or "").strip()
    action = str(payload.get("action") or "").strip()
    if not cat or not name or action not in ("pin", "unpin", "hide", "unhide", "note"):
        return {"ok": False, "error": "category / name / action(pin|unpin|hide|unhide|note) 必填"}
    ov = _contacts_load_overrides()
    o = ov.setdefault("categories", {}).setdefault(
        cat, {"pin": [], "hide": [], "notes": {}})
    o.setdefault("pin", []); o.setdefault("hide", []); o.setdefault("notes", {})
    def _drop(lst, v):
        while v in lst:
            lst.remove(v)
    if action == "pin":
        _drop(o["hide"], name)
        if name not in o["pin"]:
            o["pin"].insert(0, name)
    elif action == "unpin":
        _drop(o["pin"], name)
    elif action == "hide":
        _drop(o["pin"], name)
        if name not in o["hide"]:
            o["hide"].append(name)
    elif action == "unhide":
        _drop(o["hide"], name)
    else:
        note = str(payload.get("note") or "").strip()
        if note:
            o["notes"][name] = note
        else:
            o["notes"].pop(name, None)
    CONTACTS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONTACTS_OVERRIDES.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(ov, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(CONTACTS_OVERRIDES)
    try:
        back = json.loads(CONTACTS_OVERRIDES.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": False, "error": "写回校验失败: %s" % exc}
    return {"ok": True, "overrides": back, "msg": "已记录（重算通讯录也不会丢）"}


@app.post("/api/contacts/rebuild")
def contacts_rebuild(request: Request):
    """重算通讯录（跑 contacts_build.py，约 10-20 秒，只读轻推库）。"""
    bad = _local_only(request)
    if bad:
        return bad
    script = ROOT / "contacts_build.py"
    if not script.exists():
        return {"ok": False, "error": "找不到 %s" % script}
    py = "/usr/local/bin/python3" if Path("/usr/local/bin/python3").exists() else sys.executable
    try:
        r = subprocess.run([py, str(script)], capture_output=True, text=True, timeout=240,
                           cwd=str(ROOT))
    except Exception as exc:
        return {"ok": False, "error": "重算失败: %s" % exc}
    tail = "\n".join(((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-6:])
    return {"ok": r.returncode == 0, "output": tail}


# 统建架构文档站: 独立挂载(不依赖前端 dist), 必须先于 "/" 注册
if DOCSITE_DIST.is_dir():
    app.mount("/docsite", StaticFiles(directory=str(DOCSITE_DIST), html=True), name="docsite")

# 若前端已 build, 由后端 serve 静态产物(单端口访问)
if FRONTEND_DIST.is_dir():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST / "assets")), name="assets")
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="frontend")

    # SPA fallback: 深层路由(如 /projects /skills) 回退到 index.html
    from starlette.responses import FileResponse
    index_file = FRONTEND_DIST / "index.html"

    @app.exception_handler(404)
    async def spa_fallback(request, exc):
        # 仅对非 API 路径回退, API 404 保持原样
        if request.url.path.startswith("/api/"):
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        if request.url.path.startswith(("/assets/", "/favicon.ico")):
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        # 文档站缺页: 返回 VitePress 自己的 404, 不要回退到工作台 SPA
        if request.url.path.startswith("/docsite"):
            ds404 = DOCSITE_DIST / "404.html"
            if ds404.exists():
                return FileResponse(str(ds404), status_code=404)
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        if index_file.exists():
            return FileResponse(str(index_file))
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": "Not Found"}, status_code=404)

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("WB_PORT", "8899"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")