#!/usr/bin/env python3
"""极小静态站点服务器 —— 给"已构建产物"类服务用。

为什么不用 /site/<id>/ 子路径挂载:
  以 base='/' 构建的站点 (如未设 base 的 VitePress), 其客户端路由 base 是写死在
  JS 里的。挂在子路径下时, 首屏 HTML 能出 (资源路径重写后也能加载), 但**站内
  跳转会 404**, 因为路由把 /site/<id>/guide/x 当成自己站内的 /site/<id>/guide/x
  去找, 而它认为自己的根是 /。

  挂到"独立端口的根路径"就没有这个问题: base='/' 的站点在那里天然正确, 站内
  跳转、深链接刷新、离线资源全部正常。代价只是多一个几 MB 的 python 进程。

顺带解决了 python -m http.server 不支持 cleanUrls 的问题 (VitePress
cleanUrls: true 时链接是 /guide/x 而不是 /guide/x.html)。

用法:
  python3 site_server.py <root_dir> <port> [--host 127.0.0.1]
"""
import argparse
import functools
import mimetypes
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("application/json", ".json")
mimetypes.add_type("application/wasm", ".wasm")


class CleanUrlHandler(SimpleHTTPRequestHandler):
    """在 SimpleHTTPRequestHandler 之上补: cleanUrls 无扩展名解析 + 站点自带 404.html"""

    def translate_path(self, path):
        raw = path.split("?", 1)[0].split("#", 1)[0]
        from urllib.parse import unquote
        rel = unquote(raw).lstrip("/")
        root = Path(self.directory).resolve()

        def safe(p: Path):
            try:
                p.resolve().relative_to(root)
                return p
            except ValueError:
                return None

        cands = [root / rel] if rel else [root / "index.html"]
        if rel and not rel.endswith(".html"):
            cands.append(root / (rel + ".html"))
            cands.append(root / rel / "index.html")
        for c in cands:
            sc = safe(c)
            if sc is None:
                return str(root / "__forbidden__")
            if sc.is_file():
                return str(sc)
        # 找不到: 交给 send_head 走 404 分支
        return str(root / rel)

    def send_head(self):
        path = self.translate_path(self.path)
        p = Path(path)
        if not p.is_file():
            alt = [self.directory + "/404.html", self.directory + "/index.html"]
            for a in alt:
                if Path(a).is_file():
                    self.send_response(404)
                    ctype = self.guess_type(a)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(Path(a).stat().st_size))
                    self.end_headers()
                    return open(a, "rb")
            self.send_error(404, "File not found")
            return None
        return super().send_head()

    def log_message(self, fmt, *args):
        # ★ stderr 可能是"已经断掉的管道": 拉起本进程的父进程(后端)一旦重启/被杀,
        #   管道读端就消失了。而 BaseHTTPRequestHandler.send_response() 是先调
        #   log_request() **再**写响应头 —— 这里抛 BrokenPipeError 的话, 一个字节
        #   都发不出去, 客户端只会看到"空回复"(curl exit 52)的白页。
        #   所以日志必须做成"绝不影响服务": 写不进去就丢弃。
        try:
            sys.stderr.write("[site] %s - %s\n" % (self.address_string(), fmt % args))
            sys.stderr.flush()
        except Exception:
            pass


class SiteServer(ThreadingHTTPServer):
    daemon_threads = True          # 不留守护线程, 收到终止信号就能干净退出
    allow_reuse_address = True     # 重启时避免 TIME_WAIT 导致端口占用失败


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("port", type=int)
    ap.add_argument("--host", default="127.0.0.1")
    a = ap.parse_args()
    if not Path(a.root).is_dir():
        print("目录不存在: %s" % a.root, file=sys.stderr)
        sys.exit(2)
    handler = functools.partial(CleanUrlHandler, directory=a.root)
    httpd = SiteServer((a.host, a.port), handler)
    try:
        print("serving %s at http://%s:%d/" % (a.root, a.host, a.port), flush=True)
    except Exception:
        pass          # 输出管道已断也不影响服务
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
