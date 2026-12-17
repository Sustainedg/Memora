#!/usr/bin/env python3
"""设计稿演示站 · 单端口静态服务（可选 Basic Auth 闸门）。

为什么不用 `python3 -m http.server`：
    演示稿里有**未选定的设计方案**与内部实现口径（如 members / vip_payments
    的字段语义、方案取舍理由）。直接 http.server 绑 0.0.0.0 等于全网可读，
    需要收紧时可用本包装器的认证开关（见下）。

本包装器的行为：
    - 127.0.0.1 / ::1 的请求：**免认证**（本机自测、e2e 验收脚本照常跑）；
    - 其他来源的请求：默认与本机一样**免认证**；
    - 仅当设置了环境变量 ``DEMO_PASSWORD`` 时，其余来源才需要 HTTP Basic Auth。

当前线上配置（2026-12-08 起）：``DEMO_PASSWORD`` 置空 → 全网免认证直接可读。
认证代码保留未删：把 ``DEMO_PASSWORD`` 填回任意值即可一键恢复，无需改代码。

用法：
    python3 deploy/demo-station.py --root docs/demos --port 5290

环境变量：
    DEMO_USER      Basic Auth 用户名（默认 demo，仅认证开启时生效）
    DEMO_PASSWORD  Basic Auth 密码；为空 = 不启用认证
"""

from __future__ import annotations

import argparse
import base64
import functools
import hmac
import http.server
import os
import socket
import socketserver
import sys
from pathlib import Path

LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}


def _client_host(handler: http.server.BaseHTTPRequestHandler) -> str:
    """取真实客户端 IP。

    优先看 X-Forwarded-For 首个地址（本机前面若有反代），
    取不到再回落到 socket 对端地址。
    """
    forwarded = handler.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return handler.client_address[0] if handler.client_address else ""


class AuthedHandler(http.server.SimpleHTTPRequestHandler):
    """静态文件 + 本机免认证 / 外部 Basic Auth。"""

    server_version = "DemoStation/1.0"

    def _is_local(self) -> bool:
        return _client_host(self) in LOCAL_HOSTS

    def _unauthorized(self) -> None:
        self.send_response(401)
        # realm 必须是 latin-1 可编码的纯 ASCII：HTTP 头不允许中文，
        # 否则 send_header 抛 UnicodeEncodeError，连接直接断掉（客户端看到
        # 的是连接失败而不是 401）。
        self.send_header("WWW-Authenticate", 'Basic realm="Hongluan Demo Station"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _authorized(self) -> bool:
        demo_pw = os.environ.get("DEMO_PASSWORD", "")
        if not demo_pw:
            return True  # 未配置密码 = 不启用认证
        if self._is_local():
            return True  # 本机免认证（e2e / 本地自查）
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            raw = base64.b64decode(header[6:]).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return False
        user, _, given = raw.partition(":")
        expect_user = os.environ.get("DEMO_USER", "demo")
        # 用 compare_digest 避免计时侧信道
        return hmac.compare_digest(user, expect_user) and hmac.compare_digest(
            given, demo_pw
        )

    def do_GET(self) -> None:  # noqa: N802
        if not self._authorized():
            self._unauthorized()
            return
        super().do_GET()

    def do_HEAD(self) -> None:  # noqa: N802
        if not self._authorized():
            self._unauthorized()
            return
        super().do_HEAD()

    def log_message(self, fmt: str, *args) -> None:  # noqa: ANN002
        sys.stderr.write(
            "[demo-station] %s %s\n" % (_client_host(self), fmt % args)
        )


class DualStackServer(socketserver.ThreadingTCPServer):
    """按地址族选 socket：显式 IPv6 用 AF_INET6，通配地址用 AF_INET。

    不要在这里无条件切 AF_INET6：``socket.has_dualstack_ipv6()`` 为真时把
    ``0.0.0.0`` 交给 AF_INET6 会直接报 "Address family for hostname not
    supported"（IPv6 家族不认 IPv4 通配写法）。所以只有地址本身是 IPv6
    形式（带冒号）才用 AF_INET6，且 AF_INET6 上要绑 ``::`` 通配。
    """

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, handler, *, bind_and_activate: bool = True):
        host = addr[0] if isinstance(addr, tuple) else addr
        if isinstance(host, str) and ":" in host:
            self.address_family = socket.AF_INET6
            if host == "0.0.0.0":
                addr = ("::", addr[1]) if isinstance(addr, tuple) else "::"
        else:
            self.address_family = socket.AF_INET
        super().__init__(addr, handler, bind_and_activate=bind_and_activate)


def main() -> int:
    parser = argparse.ArgumentParser(description="Memora 前端设计演示站")
    parser.add_argument("--root", required=True, help="静态根目录（docs/demos）")
    parser.add_argument("--port", type=int, default=5290)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--bind", default=None, help="兼容旧的 --bind 参数")
    args = parser.parse_args()

    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        print(f"[demo-station] 根目录不存在：{root}", file=sys.stderr)
        return 1

    host = args.bind or args.host
    handler = functools.partial(AuthedHandler, directory=str(root))

    try:
        server = DualStackServer((host, args.port), handler)
    except OSError as exc:
        print(f"[demo-station] 端口 {args.port} 绑定失败：{exc}", file=sys.stderr)
        return 1

    auth_on = bool(os.environ.get("DEMO_PASSWORD"))
    print(
        f"[demo-station] 监听 {host}:{args.port} 根目录 {root} "
        f"认证={'开启（本机免认证）' if auth_on else '未启用'}",
        file=sys.stderr,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
