#!/usr/bin/env python3
"""项目服务扫描器 —— 从一个项目目录里自动发现"可启动的入口"。

为什么需要它
------------
个人工作台里「应用与项目」的服务清单原来是手写 apps.json 的。但现在的项目
基本都是 pnpm / monorepo 布局, 一个仓库里有多个子包、多个入口:

    trading-strategy-system/
      pnpm-workspace.yaml        packages: ["apps/*", "packages/*"]
      apps/web                   -> dev 入口 (vite, :8750)
      apps/api                   -> dev/start 入口 (tsx/fastify, :8751)
      packages/analysis-core     -> 纯库, 没有 dev, 不是服务
    jw-deep-water/
      packages/main              -> dev 入口 (vite, :80)   <-- 手写时漏掉过
      cli/command, internal/*    -> 构建期工具, 不是服务

手写会漏、会写错端口、也不知道有没有构建产物。所以让机器扫。

三类入口 (对应工作台的 services[].kind)
--------------------------------------
  web    : 有 dev/serve/preview 脚本, 起来是个能打开的页面 (vite/nuxt/vitepress)
  api    : 服务端框架 (fastify/express/nest/koa/tsx watch) 的 dev/start
  static : 已构建产物目录 (dist / .vitepress/dist / .output/public) 里有 index.html
  app    : electron 桌面应用 (main 字段 + electron 依赖)
  cli    : 一次性命令 (build / gen / download / release 等)

关键判定: 静态站的挂载模式 (mountMode)
-------------------------------------
以 base='/' 构建的站点, 其客户端路由 base 是写死在 JS 里的。把它挂到
/docsite 这种子路径下, 首屏 HTML 能出 (资源路径重写后也能加载), 但站内跳转
必 404 —— 它以为自己挂在根上。所以:

    index.html 里有 href="/..." / src="/..." 这种"根绝对路径"引用  -> port  模式
    没有 (全是 ./ 相对路径, 或设了 <base href>)                    -> inline 模式

port 模式要分配一个独立端口跑静态服务器(工作台的 site_server.py); inline
模式零进程直接挂 /site/<id>/。**这个判据必须自动探, 不能靠人记。**

用法
----
  # 扫单个项目
  python3 service_scanner.py ~/Downloads/project/mine/jw-deep-water --id jw-deep

  # 扫整个 apps.json 里登记的所有项目, 并输出"漏登/失效"对比
  python3 service_scanner.py --config apps.json --diff

  # 机器可读
  python3 service_scanner.py <root> --json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
from pathlib import Path

# ── 遍历/识别时要跳过的目录 ────────────────────────────────────────────────
SKIP_DIRS = {
    "node_modules", ".git", "dist", "build", ".next", ".nuxt", ".output",
    "__pycache__", ".venv", "venv", "coverage", ".turbo", ".cache", ".vite",
    ".idea", ".vscode", "release", "out", "target",
}
# 路径里出现这些片段 -> 不是可启动的包 (备份/生成物/测试夹具/示例)
SKIP_PATH_PARTS = (
    "/backups/", "/backup/", "/generated/", "/__tests__/", "/__mocks__/",
    "/fixtures/", "/e2e/", "/.vitepress/cache/", "/.vitepress/dist/",
    "/prisma/generated/", "/node_modules/",
)
# 包名像这些 -> 构建期工具/纯配置包, 不是运行入口
SKIP_NAME_RE = re.compile(
    r"(^@types/|eslint-plugin|eslint-config|stylelint-config|prettier-config|"
    r"tsconfig|prisma-client-[0-9a-f]{16,}|^@?[\w-]*/(config|types|utils)$)")

# ── 框架识别 ──────────────────────────────────────────────────────────────
FRONT_FW = {
    "vite": "vite", "vitepress": "vitepress", "nuxt": "nuxt", "next": "next",
    "@vitejs/plugin-vue": "vite", "@vitejs/plugin-react": "vite",
    "umi": "umi", "vue-cli-service": "vue-cli", "@angular/core": "angular",
}
API_FW = {
    "fastify": "fastify", "express": "express", "@nestjs/core": "nest",
    "koa": "koa", "hapi": "hapi", "@hapi/hapi": "hapi", "hono": "hono",
}
# 各框架 dev server 的默认端口 (探不到配置时的兜底)
FW_DEFAULT_PORT = {"vite": 5173, "vitepress": 5173, "nuxt": 3000, "next": 3000,
                   "umi": 8000, "vue-cli": 8080, "angular": 4200}
# dev / serve 类脚本名 (起来是个常驻服务的)
DEV_SCRIPT_RE = re.compile(r"^(dev|serve|start|docs:dev|docs:preview|preview)(:[\w-]+)?$")
# 已构建产物的候选目录 (相对包根)
STATIC_CANDIDATES = ("dist", "dist/build", "build", "docs/.vitepress/dist",
                     ".output/public", "public/dist", "dist/h5", "web/dist")
# 根绝对路径引用: 静态站能不能挂子路径的判据
ABS_REF_RE = re.compile(rb'(?:href|src)="/[^/]')
# 显式声明的 base (有它说明站点本来就是按子路径构建的, 可以 inline)
BASE_TAG_RE = re.compile(rb'<base[^>]+href="([^"]+)"', re.I)


def _read_text(p: Path, n: int = 400_000) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="ignore")[:n]
    except Exception:
        return ""


def _load_json(p: Path):
    try:
        return json.loads(_read_text(p))
    except Exception:
        return None


# ── 1. 包管理器 / monorepo ────────────────────────────────────────────────
def detect_package_manager(root: Path) -> dict:
    """packageManager 字段 > lockfile。同时给出"该用哪个命令安装"。"""
    out = {"name": "", "source": "", "lock": "", "install": "", "run": ""}
    pkg = _load_json(root / "package.json") or {}
    pm = pkg.get("packageManager") or ""
    if pm:
        out["name"] = pm.split("@")[0]
        out["source"] = "package.json:packageManager"
    for f, nm in [("pnpm-lock.yaml", "pnpm"), ("bun.lockb", "bun"),
                  ("yarn.lock", "yarn"), ("package-lock.json", "npm")]:
        if (root / f).exists():
            out["lock"] = f
            if not out["name"]:
                out["name"] = nm
                out["source"] = "lockfile"
            break
    if not out["name"]:
        out["name"] = "npm"
        out["source"] = "default"
    n = out["name"]
    out["install"] = {"pnpm": "pnpm install", "yarn": "yarn", "bun": "bun install",
                      "npm": "npm install"}.get(n, "npm install")
    out["run"] = {"pnpm": "pnpm", "yarn": "yarn", "bun": "bun",
                  "npm": "npm run"}.get(n, "npm run")
    return out


def detect_workspace(root: Path) -> list[str]:
    """返回 workspace 的子包 glob 列表 (空 = 不是 monorepo)"""
    pats: list[str] = []
    pnpm_ws = root / "pnpm-workspace.yaml"
    if pnpm_ws.exists():
        for line in _read_text(pnpm_ws, 8000).splitlines():
            s = line.strip()
            m = re.match(r'^-\s*["\']?([^"\'\s#]+)["\']?\s*$', s)
            if m:
                pats.append(m.group(1))
    pkg = _load_json(root / "package.json") or {}
    ws = pkg.get("workspaces")
    if isinstance(ws, list):
        pats += [str(x) for x in ws]
    elif isinstance(ws, dict):
        pats += [str(x) for x in (ws.get("packages") or [])]
    lerna = _load_json(root / "lerna.json") or {}
    if isinstance(lerna.get("packages"), list):
        pats += [str(x) for x in lerna["packages"]]
    return [p for p in dict.fromkeys(pats) if p]


def expand_workspace(root: Path, patterns: list[str]) -> list[Path]:
    """把 workspace glob 展开成真实的包目录 (含 package.json)。

    用 glob 展开而不是盲目 os.walk —— 这样 apps/* 不会把
    apps/api/prisma/generated 这种生成物也扫进来。
    """
    found: list[Path] = []
    for pat in patterns:
        for hit in sorted(root.glob(pat.rstrip("/"))):
            if hit.is_dir() and (hit / "package.json").is_file():
                found.append(hit)
    return list(dict.fromkeys(found))


def find_package_roots(root: Path, max_depth: int = 3) -> tuple[list[Path], str]:
    """定位一个仓库里所有"包根"。返回 (包目录列表, 布局说明)。

    有 workspace 配置 -> 只按 glob 展开 (精确)。
    没有 (如 low-code: 多项目共处一仓但没写 workspace) -> 限深遍历兜底。
    """
    pats = detect_workspace(root)
    if pats:
        return expand_workspace(root, pats), "workspace:" + ",".join(pats)
    out = [root] if (root / "package.json").is_file() else []
    for dp, dn, fn in os.walk(root):
        d = Path(dp)
        try:
            rel_depth = len(d.relative_to(root).parts)
        except ValueError:
            dn[:] = []
            continue
        if rel_depth >= max_depth:
            dn[:] = []
        dn[:] = [x for x in dn
                 if x not in SKIP_DIRS and not x.startswith(".")
                 and not any(s in str(d / x) + "/" for s in SKIP_PATH_PARTS)]
        if "package.json" in fn and d != root:
            out.append(d)
    return list(dict.fromkeys(out)), "walk(no-workspace)"


def _skip_pkg(pkg_dir: Path, root: Path, pkg: dict) -> str:
    """该包是否应跳过。返回跳过原因, 空串 = 保留。"""
    s = "/" + str(pkg_dir.relative_to(root)).replace(os.sep, "/") + "/"
    for frag in SKIP_PATH_PARTS:
        if frag in s:
            return "路径含 %s" % frag.strip("/")
    name = pkg.get("name") or ""
    if SKIP_NAME_RE.search(name):
        return "构建期工具/纯配置包 (%s)" % name
    return ""


# ── 2. 包类型判定 ────────────────────────────────────────────────────────
def classify(pkg_dir: Path, pkg: dict) -> dict:
    deps = {}
    for k in ("dependencies", "devDependencies", "peerDependencies"):
        deps.update(pkg.get(k) or {})
    fw = ""
    for k, v in FRONT_FW.items():
        if k in deps:
            fw = v
            break
    api_fw = ""
    for k, v in API_FW.items():
        if k in deps:
            api_fw = v
            break
    is_electron = "electron" in deps or bool(pkg.get("main", "").startswith("dist/main"))
    scripts = pkg.get("scripts") or {}
    has_dev = any(DEV_SCRIPT_RE.match(s) for s in scripts)
    # 只有 build/typecheck/lint 的包 = 纯库, 没有可启动入口
    role = "lib"
    if has_dev:
        role = "app"
    elif fw or api_fw:
        role = "app"
    elif scripts:
        role = "tool"
    return {"framework": fw, "apiFramework": api_fw, "electron": is_electron,
            "role": role, "deps": deps}


# ── 3. 端口解析 ──────────────────────────────────────────────────────────
def _brace_block(text: str, key: str) -> str:
    """取 `key: { ... }` 的块内容 (括号配对), 找不到返回空"""
    m = re.search(re.escape(key) + r"\s*:\s*\{", text)
    if not m:
        return ""
    i = m.end() - 1
    depth = 0
    for j in range(i, min(len(text), i + 4000)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return text[i:j + 1]
    return ""


def resolve_port(pkg_dir: Path, script_name: str, script_cmd: str,
                 cls: dict, build_id: str) -> tuple[int, str]:
    """按优先级定端口: 脚本参数 > 框架配置文件 > .env > 框架默认。

    返回 (端口, 来源说明)。0 = 定不下来(交给人工/默认)。
    """
    # (a) 脚本里显式 --port
    m = re.search(r"--port[= ](\d+)", script_cmd) or re.search(r"-p\s+(\d+)", script_cmd)
    if m:
        return int(m.group(1)), "脚本参数"

    fw = cls["framework"] or cls["apiFramework"]
    # Electron 桌面应用没有端口概念 (它开自己的窗口), 不能套用框架默认值 ——
    # 否则会给一个 5173 这种假端口, 用户点了启动却发现没人监听。
    if cls.get("electron"):
        return 0, "Electron 桌面应用, 无端口"
    # (b) 框架配置
    for f in list(pkg_dir.glob("vite.config.*")) + list(pkg_dir.glob("vitest.config.*")):
        blk = _brace_block(_read_text(f, 20000), "server")
        m = re.search(r"\bport\s*:\s*(\d+)", blk)
        if m:
            return int(m.group(1)), f"{f.name}:server.port"
    for f in list(pkg_dir.glob("nuxt.config.*")):
        t = _read_text(f, 20000)
        m = (re.search(r"\bport\s*:\s*(\d+)", _brace_block(t, "devServer"))
             or re.search(r"\bport\s*:\s*(\d+)", t))
        if m:
            return int(m.group(1)), f"{f.name}"
    for f in list(pkg_dir.glob("vue.config.*")):
        m = re.search(r"\bport\s*:\s*(\d+)", _read_text(f, 20000))
        if m:
            return int(m.group(1)), f"{f.name}"
    if cls["apiFramework"]:
        # 服务端常写成 `process.env.XXX_PORT || 3000` 或 app.listen({port})
        # 扫入口附近的源码。注意: 只抽端口数字, 绝不把 .env 里的其他值带出来。
        entry_files = []
        for pat in ("src/index.*", "src/server.*", "src/main.*", "src/app.*"):
            entry_files += list(pkg_dir.glob(pat))
        for f in entry_files[:4]:
            t = _read_text(f, 20000)
            m = re.search(r"env\.(\w*PORT\w*)\s*(?:\|\||\?\?)\s*(\d{2,5})", t)
            if m:
                return int(m.group(2)), "%s: env.%s || %s" % (f.name, m.group(1), m.group(2))
            m = (re.search(r"listen\(\s*\{[^}]*port\s*:\s*(\d{2,5})", t)
                 or re.search(r"\bport\s*[:=]\s*(\d{2,5})", t))
            if m:
                return int(m.group(1)), "%s:port" % f.name
    # (c) .env —— 键名不固定 (PORT / API_PORT / VITE_PORT / SERVER_PORT ...),
    #     所以匹配"任意以 _PORT 结尾的键", 而不是写死几个候选。
    for envf in [".env", ".env.development", ".env.local", ".env.development.local"]:
        t = _read_text(pkg_dir / envf, 8000)
        hits = re.findall(r"^\s*(\w*PORT)\s*=\s*[\"']?(\d{2,5})[\"']?\s*$", t, re.M)
        if hits:
            # 优先 VITE_/dev 类键, 否则取第一个
            for k, v in hits:
                if k.startswith(("VITE_", "DEV_")):
                    return int(v), "%s:%s" % (envf, k)
            return int(hits[0][1]), "%s:%s" % (envf, hits[0][0])
    # (d) 框架默认 (仅 dev 类脚本才有意义)
    if fw in FW_DEFAULT_PORT and DEV_SCRIPT_RE.match(script_name):
        return FW_DEFAULT_PORT[fw], "框架默认(可能被占用, 建议核对)"
    if cls["apiFramework"]:
        return 0, "未探到(服务端端口通常在 .env 或启动参数里, 建议手动核对)"
    return 0, "未探到"


# ── 4. 静态产物 + 挂载模式 ───────────────────────────────────────────────
def detect_python_service(d: Path, root: Path) -> list[dict]:
    """识别 Python 后端服务。

    有些项目的前后端并列, 后端没有 package.json (低码工作台 workbench/backend
    是 FastAPI, ONES 审批台是 FastAPI, wiki-dashboard/backend 也是)。只扫
    package.json 会把这些入口整个看不见 —— 但它们恰恰是最该纳入的服务。
    """
    out = []
    if not d.is_dir():
        return out
    entry = None
    for cand in ("server.py", "main.py", "app.py", "run.py", "api.py"):
        if (d / cand).is_file():
            entry = d / cand
            break
    if not entry:
        return out
    t = _read_text(entry, 30000)
    fw = ""
    for k, v in (("fastapi", "fastapi"), ("flask", "flask"), ("django", "django"),
                 ("uvicorn", "uvicorn"), ("starlette", "starlette")):
        if re.search(r"\b%s\b" % k, t, re.I):
            fw = v
            break
    if not fw and (d / "requirements.txt").is_file():
        req = _read_text(d / "requirements.txt", 8000).lower()
        for k in ("fastapi", "flask", "django", "uvicorn"):
            if k in req:
                fw = k
                break
    if not fw:
        return out
    # 端口: uvicorn.run(port=8787) / --port 8787 / 环境变量兜底
    port, src = 0, "未探到"
    m = (re.search(r"uvicorn\.run\([^)]*port\s*=\s*(\d{2,5})", t, re.S)
         or re.search(r"--port[\"'\s,]+(\d{2,5})", t)
         or re.search(r"port\s*=\s*int\([^)]*?(\d{2,5})", t)
         or re.search(r"port\s*[:=]\s*(\d{2,5})", t))
    if m:
        port, src = int(m.group(1)), "%s:%s" % (entry.name, "uvicorn.run/port")
    if not port:
        for envf in (".env", ".env.local"):
            t2 = _read_text(d / envf, 8000)
            hits = re.findall(r"^\s*(\w*PORT)\s*=\s*[\"']?(\d{2,5})", t2, re.M)
            if hits:
                port, src = int(hits[0][1]), "%s:%s" % (envf, hits[0][0])
                break
    rel = str(d.relative_to(root)) or "."
    out.append({"rel": rel, "kind": "api", "script": "", "framework": fw,
                "cmd": '{python} "%s"' % entry, "port": port, "portSource": src,
                "runDir": rel, "confidence": "high" if port else "medium",
                "python": True})
    return out


def _script_target_dir(pkg_dir: Path, cmd: str) -> str:
    """从脚本命令里解析它实际服务的**子目录**。

    例: `vitepress dev docs`  -> 站点在 docs/ 下, 服务目录应该是 <包>/docs
        `vite build`          -> 无子目录, 返回 ""
        `vite --port 5180 docs` -> "docs"

    不解析的话, lcdp-diff 这种"根 package.json 里同时有 electron dev 和
    vitepress docs:dev"的仓库, 4 个入口会全被算成同一个根目录, 既认不出
    文档站、也去不了重。
    """
    for tok in re.split(r"\s+", cmd.strip()):
        t = tok.strip("'\"")
        if not t or t.startswith("-"):
            continue
        if t in ("vite", "vitepress", "nuxt", "next", "serve", "electron-vite",
                 "vue-cli-service", "dev", "build", "preview", "start", "run",
                 "docs", "docs:dev"):
            if t not in ("docs",):       # 裸 `docs` 只在 vitepress 位置参数时才当目录
                continue
        if (pkg_dir / t).is_dir():
            return t
    return ""


def static_mount_mode(sd: Path) -> tuple[str, str]:
    """探静态站该用哪种挂载: ('inline'|'port'|'none', 原因)

    base='/' 构建的站点挂子路径必坏(客户端路由不认), 必须独立端口。
    判据: index.html 头部有没有 href="/..." / src="/..." 根绝对引用。
    """
    idx = sd / "index.html"
    if not idx.is_file():
        return "none", "无 index.html"
    head = idx.read_bytes()[:200_000]
    mb = BASE_TAG_RE.search(head)
    if mb and not mb.group(1).startswith(b"."):
        return "inline", "<base href=%s> 已声明子路径, 可零进程挂载" % mb.group(1).decode("utf-8", "ignore")
    n = len(ABS_REF_RE.findall(head))
    if n:
        return "port", "index.html 有 %d 处根绝对路径引用(站点按 base=/ 构建), 挂子路径会让站内跳转 404" % n
    return "inline", "资源全为相对路径, 可零进程挂载"


def detect_static(pkg_dir: Path) -> list[dict]:
    """找已构建产物目录并判定挂载模式。

    同一个产物常被复制/软链到多处 (dist 与 .output/public), index.html 完全
    一样。按 index.html 内容哈希去重, 只留最短的那条路径, 其余记为别名 ——
    否则会在服务清单里出现两条一模一样的"静态站"。
    """
    seen: dict[str, dict] = {}
    for rel in STATIC_CANDIDATES:
        sd = pkg_dir / rel
        idx = sd / "index.html"
        if not idx.is_file():
            continue
        try:
            import hashlib
            h = hashlib.md5(idx.read_bytes()[:200_000]).hexdigest()
        except Exception:
            h = rel
        mode, why = static_mount_mode(sd)
        if h in seen:
            seen[h].setdefault("aliases", []).append(rel)
            continue
        seen[h] = {"rel": rel, "abs": str(sd), "mountMode": mode, "reason": why,
                   "files": sum(1 for _ in sd.rglob("*") if _.is_file()),
                   "aliases": []}
    return list(seen.values())


# ── 5. 扫描一个项目 ──────────────────────────────────────────────────────
def scan_project(root: Path, pid: str = "", name: str = "", used_ports: set | None = None) -> dict:
    used_ports = used_ports if used_ports is not None else set()
    res = {"id": pid or root.name, "path": str(root), "exists": root.is_dir(),
           "packages": [], "services": [], "notes": []}
    if not res["exists"]:
        res["notes"].append("目录不存在")
        return res
    pm = detect_package_manager(root)
    pkg_roots, layout = find_package_roots(root)
    res["packageManager"] = pm
    res["layout"] = layout
    res["isMonorepo"] = bool(detect_workspace(root))
    res["rootScripts"] = sorted(((_load_json(root / "package.json") or {}).get("scripts") or {}).keys())

    # 有 workspace 配置时只按 glob 展开。若磁盘上还有 glob 之外的包
    # (templates/、examples/ 之类), 提醒一句 —— 不能让它们无声消失。
    ws_pats = detect_workspace(root)
    if ws_pats:
        globbed = {p.resolve() for p in pkg_roots}
        for dp, dn, fn in os.walk(root):
            d = Path(dp)
            try:
                if len(d.relative_to(root).parts) >= 4:
                    dn[:] = []
                    continue
            except ValueError:
                continue
            dn[:] = [x for x in dn if x not in SKIP_DIRS and not x.startswith(".")]
            if "package.json" in fn and d.resolve() not in globbed and d != root:
                s = "/" + str(d.relative_to(root)).replace(os.sep, "/") + "/"
                if not any(fr in s for fr in SKIP_PATH_PARTS):
                    nm = (_load_json(d / "package.json") or {}).get("name", "")
                    res["notes"].append(
                        "workspace glob 之外的包: %s (%s) —— 未纳入扫描, 如需登记请手动加"
                        % (d.relative_to(root), nm))

    for pk in pkg_roots:
        pkg = _load_json(pk / "package.json") or {}
        why = _skip_pkg(pk, root, pkg)
        rel = str(pk.relative_to(root)) or "."
        if why:
            res["notes"].append("跳过 %s (%s)" % (rel, why))
            continue
        cls = classify(pk, pkg)
        scripts = pkg.get("scripts") or {}
        statics = detect_static(pk)
        # 依赖装了没? node_modules 可能在包内, 也可能被 hoist 到 workspace 根。
        # 没装的话服务根本起不来 (vite: command not found), 提前标出来,
        # 免得用户点了启动看到一个看不懂的报错。
        deps_ok = (pk / "node_modules").is_dir() or (root / "node_modules").is_dir()
        entry = {"rel": rel, "name": pkg.get("name", ""), "role": cls["role"],
                 "framework": cls["framework"] or cls["apiFramework"] or "",
                 "electron": cls["electron"], "scripts": sorted(scripts.keys()),
                 "statics": statics, "entries": [],
                 "depsInstalled": deps_ok,
                 "installCmd": ("%s install" % pm["name"] if pm["name"] != "npm"
                                else "npm install")}
        svc_id_base = (pid or root.name) + "-" + re.sub(r"[^\w]+", "-", (pkg.get("name") or rel).lstrip("@") ).strip("-").lower()

        # 常驻服务入口
        for sname in sorted(scripts):
            if not DEV_SCRIPT_RE.match(sname):
                continue
            cmd = scripts[sname]
            if sname.startswith(("docs:preview", "preview")) and not re.search(r"vite|nuxt|serve|next", cmd):
                continue
            port, src = resolve_port(pk, sname, cmd, cls, svc_id_base)
            kind = "api" if (cls["apiFramework"] and not cls["framework"]) else "web"
            if cls["electron"] and sname in ("dev", "start", "preview"):
                kind = "app"
            # runDir = **命令的工作目录** = 包目录 (package.json 所在处)。
            # 注意别把 `vitepress dev docs` 里的 docs 当工作目录 —— 那条命令是从
            # 包根执行的, docs 只是"站点源目录"。站点目录另存为 siteDir 供参考。
            run_rel = rel
            if port:
                used_ports.add(port)
            rid = svc_id_base + "-" + re.sub(r"[^\w]+", "-", sname).strip("-")
            it = {
                "id": rid, "kind": kind, "script": sname, "cmd": cmd,
                "port": port, "portSource": src,
                "runDir": run_rel, "pkgDir": rel,
                "siteDir": _script_target_dir(pk, cmd),
                "depsInstalled": deps_ok,
                "confidence": "high" if (port or kind == "app") else "medium",
            }
            # 提前把"起来了也白起"的坑标出来, 不要等用户点了才知道
            hints = []
            if not deps_ok:
                hints.append("依赖未安装: 先执行 %s" % entry["installCmd"])
            if 0 < port < 1024:
                hints.append("端口 %d < 1024, 普通用户无权限绑定 (需 root 或改端口)" % port)
            if hints:
                it["hints"] = hints
            entry["entries"].append(it)
        # 构建产物 (静态站) —— staticDir 一律写成"项目相对路径", 与工作台
        # apps.json 的口径一致 (包相对路径会让配置对不上)。
        pkg_prefix = "" if rel == "." else rel + "/"
        for st in statics:
            if st["mountMode"] == "none":
                continue
            entry["entries"].append({
                "id": svc_id_base + "-dist", "kind": "static",
                "staticDir": pkg_prefix + st["rel"], "pkgDir": rel,
                "mountMode": st["mountMode"], "files": st["files"],
                "reason": st["reason"], "aliases": st.get("aliases", []),
                "runDir": pkg_prefix + st["rel"], "confidence": "high",
            })
        # 打包/一次性命令: 只记下来, 不默认登记 (避免噪声)
        oneshots = [s for s in sorted(scripts)
                    if not DEV_SCRIPT_RE.match(s)
                    and re.match(r"^(build|gen|dist|release|screens|manual|download|test|typecheck|sync)", s)]
        entry["oneshots"] = oneshots

        res["packages"].append(entry)
        res["services"] += entry["entries"]

    # Python 后端 (没有 package.json 的服务端) —— 前几轮手写时最容易漏的一类
    for d in _python_dirs(root):
        for svc in detect_python_service(d, root):
            base = (pid or root.name) + "-" + re.sub(r"[^\w]+", "-", d.name.lower()).strip("-")
            svc["id"] = base
            used_ports.add(svc.get("port") or 0)
            res["services"].append(svc)
            res["packages"].append({"rel": svc["rel"], "name": "(python)", "role": "app",
                                    "framework": svc["framework"], "electron": False,
                                    "scripts": [], "statics": [], "oneshots": [],
                                    "entries": [svc]})
    # 去重: 同一个"目录 + 类型 + 端口"只留一条。
    # 典型场景: docs:dev 与 docs:preview 服务的是同一个 docs 目录、同一个端口;
    # 不去重会在服务清单里堆出一串看着一模一样的入口。
    dedup, seen = [], set()
    for s in res["services"]:
        key = (s.get("kind"), (s.get("runDir") or s.get("staticDir") or "").strip("/"),
               s.get("port") or 0)
        if key in seen:
            continue
        seen.add(key)
        dedup.append(s)
    res["services"] = dedup
    return res


def _python_dirs(root: Path, max_depth: int = 4) -> list[Path]:
    """找可能含 Python 服务入口的目录"""
    out = []
    for dp, dn, fn in os.walk(root):
        d = Path(dp)
        try:
            if len(d.relative_to(root).parts) >= max_depth:
                dn[:] = []
                continue
        except ValueError:
            continue
        dn[:] = [x for x in dn if x not in SKIP_DIRS and not x.startswith(".")]
        if any(f in fn for f in ("server.py", "main.py", "app.py", "run.py")):
            s = "/" + str(d.relative_to(root)).replace(os.sep, "/") + "/"
            if not any(fr in s for fr in SKIP_PATH_PARTS):
                out.append(d)
    return out


# ── 6. 与已登记配置对比 ──────────────────────────────────────────────────
def diff_against_config(scan: dict, cfg: dict) -> dict:
    """对比"磁盘真相"与"已登记配置"。

    两个概念别混:
      missing (漏登) = 扫描器在磁盘上找到的入口, 配置里没有对应登记
      stale  (失效) = 配置里登记了, 但它指向的目录在磁盘上**不存在**
                      (项目挪走了 / 产物删了 / 路径写错了)

    只把"登记项指向的目录不存在"算失效。不能用"扫描器没产出同名服务"来判失效
    —— 扫描器本来就只认它懂的那几类入口(cli 命令、python 服务在早期版本里
    就扫不出来), 那会把一堆好登记误判成失效。
    """
    proj = None
    for cat in cfg.get("categories", []):
        for p in cat.get("projects", []):
            if p.get("id") == scan["id"]:
                proj = p
    if not proj:
        return {"registered": 0, "missing": scan["services"], "stale": [],
                "note": "配置里没有这个项目 (新项目?)"}
    reg = proj.get("services") or []
    if not reg and proj.get("cmd"):
        reg = [{"id": proj["id"], "kind": proj.get("type", "web"), "dir": ""}]
    if not reg and proj.get("children"):
        reg = proj["children"]

    def _norm(x):
        # 登记项不写 dir 表示"项目根", 归一成 "."; 扫出来的也叫 "."
        v = (x or "").strip().strip("/")
        return v or "."

    reg_dirs = {_norm(s.get("dir") or s.get("staticDir")) for s in reg}

    # 漏登: 扫到的入口, 其目录没有任何登记项指向
    missing = []
    for s in scan["services"]:
        d = _norm(s.get("runDir") or s.get("staticDir"))
        if d and d not in reg_dirs:
            missing.append(s)

    # 失效: 登记项指向的目录在磁盘上不存在
    root = Path(scan["path"])
    stale = []
    for s in reg:
        d = _norm(s.get("dirname") or s.get("dir") or s.get("staticDir"))
        if not d:
            continue
        if not (root / d).exists():
            stale.append(s)
    return {"registered": len(reg), "missing": missing, "stale": stale}


def free_port(start: int = 8791, end: int = 8850, used: set | None = None) -> int:
    used = used or set()
    for p in range(start, end):
        if p in used:
            continue
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", p))
            s.close()
            return p
        except OSError:
            continue
        finally:
            try:
                s.close()
            except Exception:
                pass
    return 0


def main():
    ap = argparse.ArgumentParser(description="项目服务扫描器")
    ap.add_argument("root", nargs="?", help="项目根目录")
    ap.add_argument("--id", default="", help="项目 id (用于生成服务 id)")
    ap.add_argument("--name", default="", help="项目名")
    ap.add_argument("--config", help="apps.json 路径, 配合 --diff 做对比")
    ap.add_argument("--diff", action="store_true", help="输出'漏登/失效'对比")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    a = ap.parse_args()

    if a.config and a.diff and not a.root:
        cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
        used: set = set()
        allout = {"projects": [], "summary": {"missing": 0, "stale": 0, "services": 0}}
        for cat in cfg.get("categories", []):
            for p in cat.get("projects", []):
                root = Path(os.path.expanduser(p.get("path", "")))
                sc = scan_project(root, p["id"], p.get("name", ""), used)
                dd = diff_against_config(sc, cfg)
                allout["projects"].append({"id": p["id"], "name": p.get("name", ""),
                                           "layout": sc["layout"],
                                           "packageManager": sc["packageManager"]["name"],
                                           "services": sc["services"], "diff": dd,
                                           "notes": sc["notes"]})
                allout["summary"]["missing"] += len(dd["missing"])
                allout["summary"]["stale"] += len(dd["stale"])
                allout["summary"]["services"] += len(sc["services"])
        if a.json:
            print(json.dumps(allout, ensure_ascii=False, indent=2))
        else:
            print("=== 漏登/失效扫描 (共 %d 个扫描到的服务) ===" % allout["summary"]["services"])
            for pj in allout["projects"]:
                dd = pj["diff"]
                flag = "⚠️" if (dd["missing"] or dd["stale"]) else "✅"
                print("\n%s [%s] %s  (%s / %s)" % (flag, pj["id"], pj["name"],
                                                   pj["packageManager"], pj["layout"]))
                print("   扫到 %d 服务, 已登记 %d" % (len(pj["services"]), dd["registered"]))
                for m in dd["missing"]:
                    print("   ➕ 漏登: %-34s kind=%-7s port=%s" % (
                        m.get("runDir") or m.get("staticDir"), m.get("kind"), m.get("port") or "-"))
                for s in dd["stale"]:
                    print("   ❌ 失效: %-34s kind=%s" % (
                        s.get("dir") or s.get("staticDir"), s.get("kind")))
                for n in pj["notes"]:
                    print("        · %s" % n)
        return

    if not a.root:
        ap.error("需要 root 或 --config --diff")
    root = Path(os.path.expanduser(a.root))
    sc = scan_project(root, a.id or root.name, a.name, set())
    if a.json:
        print(json.dumps(sc, ensure_ascii=False, indent=2))
        return
    print("项目: %s" % sc["path"])
    print("包管理器: %s (%s)   lock: %s" % (sc["packageManager"]["name"],
                                            sc["packageManager"]["source"],
                                            sc["packageManager"]["lock"] or "-"))
    print("布局: %s" % sc["layout"])
    print("根 scripts: %s" % sc["rootScripts"])
    for pk in sc["packages"]:
        print("\n  包 %-28s [%s/%s]%s" % (pk["rel"], pk["role"],
                                          pk["framework"] or "-",
                                          " electron" if pk["electron"] else ""))
        for s in pk["entries"]:
            if s["kind"] == "static":
                print("     📄 %-8s %-30s %-7s %s" % (s["kind"], s["staticDir"],
                                                      s["mountMode"], s["reason"]))
            else:
                print("     ▶ %-8s %-22s :%-6s  %s" % (s["kind"], s["script"],
                                                       s["port"] or "-", s["portSource"]))
        if pk["oneshots"]:
            print("     ⚡ 其他命令: %s" % ", ".join(pk["oneshots"]))
    for n in sc["notes"]:
        print("\n  · %s" % n)


if __name__ == "__main__":
    main()
