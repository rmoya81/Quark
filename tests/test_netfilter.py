"""Network filtered by domain for run_shell (--shell-allow-domain): the proxy, the
domain list, the sandbox wiring, and (where bwrap works) the real thing."""

from __future__ import annotations

import http.server
import os
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from quark import config
from quark.tools import netfilter
from quark.tools.netfilter import (
    BRIDGE_PORT,
    DomainListError,
    DomainProxy,
    host_allowed,
    normalize_domains,
)
from quark.tools.sandbox import build_sandboxed_argv, build_seatbelt_argv, seatbelt_profile
from quark.tools.shell import RunShellTool

# The domain filter works inside bwrap (Linux) or Seatbelt (macOS) through a Unix socket;
# on Windows run_shell has no sandbox, so --shell-allow-domain refuses commands there.
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="no shell sandbox on Windows")


# -- the domain list --------------------------------------------------------------------------


def test_normalize_domains_cleans_and_expands_presets():
    assert normalize_domains(["GitHub.com.", "https://pypi.org/simple", "*.example.org", "api.x.io:443"]) == [
        "github.com",
        "pypi.org",
        "example.org",
        "api.x.io",
    ]
    assert normalize_domains("a.com, b.com  a.com") == ["a.com", "b.com"]
    assert "files.pythonhosted.org" in normalize_domains(["@python"])
    dev = normalize_domains(["@dev"])
    assert {"pypi.org", "registry.npmjs.org", "github.com", "crates.io", "proxy.golang.org"} <= set(dev)
    assert normalize_domains(["10.0.0.5", "[::1]"]) == ["10.0.0.5", "::1"]


@pytest.mark.parametrize("bad", ["*", "@nope", "exa$mple.com", "bad_host!.com", "..", "http://"])
def test_normalize_domains_rejects_what_is_not_a_domain(bad):
    with pytest.raises(DomainListError):
        normalize_domains([bad])


def test_host_allowed_matches_the_name_and_its_subdomains_only():
    allowed = ["github.com", "10.0.0.5"]
    assert host_allowed("github.com", allowed)
    assert host_allowed("API.GitHub.com.", allowed)
    assert host_allowed("codeload.github.com", allowed)
    assert not host_allowed("evilgithub.com", allowed)
    assert not host_allowed("github.com.evil.net", allowed)
    assert not host_allowed("", allowed)
    assert host_allowed("10.0.0.5", allowed)
    assert not host_allowed("10.0.0.6", allowed)
    assert not host_allowed("5.0.0.10.in-addr.arpa", ["10.0.0.5"])


def test_resolve_shell_allow_domains_flag_env_and_config(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "load_saved_config", lambda: {"shell_allow_domains": ["@node"]})
    monkeypatch.delenv("QUARK_SHELL_ALLOW_DOMAINS", raising=False)
    assert "registry.npmjs.org" in config.resolve_shell_allow_domains()
    monkeypatch.setenv("QUARK_SHELL_ALLOW_DOMAINS", "pypi.org,github.com")
    assert config.resolve_shell_allow_domains() == ["pypi.org", "github.com"]
    assert config.resolve_shell_allow_domains(["gitlab.com"]) == ["gitlab.com"]
    monkeypatch.delenv("QUARK_SHELL_ALLOW_DOMAINS")
    monkeypatch.setattr(config, "load_saved_config", lambda: {})
    assert config.resolve_shell_allow_domains() == []
    with pytest.raises(ValueError):
        config.resolve_shell_allow_domains(["@nope"])


def test_cli_accepts_repeated_and_comma_separated_domains():
    from quark.cli import build_parser

    args = build_parser().parse_args(["--shell-allow-domain", "github.com,pypi.org", "--shell-allow-domain", "@node"])
    assert config.resolve_shell_allow_domains(args.shell_allow_domain)[:2] == ["github.com", "pypi.org"]


# -- the proxy, outside any sandbox -----------------------------------------------------------


class _Hello(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = f"hello {self.path} host={self.headers.get('Host')} conn={self.headers.get('Connection')}".encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def local_site(monkeypatch):
    """A plain HTTP server on 127.0.0.1, with the loopback guard relaxed for the test
    (it normally refuses names that resolve to loopback) and no upstream proxy."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Hello)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(netfilter, "_forbidden_address", lambda address: False)
    monkeypatch.setattr(netfilter, "_upstream_proxy", lambda scheme, host: None)
    yield server.server_address[1]
    server.shutdown()


def _ask(proxy: DomainProxy, request: bytes) -> bytes:
    if proxy.unix:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.connect(proxy.socket_path)
    else:
        sock = socket.create_connection(("127.0.0.1", proxy.port))
    sock.settimeout(10)
    sock.sendall(request)
    data = b""
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            break
        data += chunk
    sock.close()
    return data


@pytest.mark.parametrize("unix", [True, False] if hasattr(socket, "AF_UNIX") else [False])
def test_proxy_forwards_plain_http_to_an_allowed_host(local_site, unix):
    with DomainProxy(["localhost"], unix=unix) as proxy:
        reply = _ask(
            proxy,
            f"GET http://localhost:{local_site}/x?y=1 HTTP/1.1\r\nHost: localhost:{local_site}\r\n"
            "Proxy-Connection: keep-alive\r\n\r\n".encode(),
        )
    assert reply.startswith(b"HTTP/1.0 200") or reply.startswith(b"HTTP/1.1 200")
    assert b"hello /x?y=1" in reply
    assert b"conn=close" in reply  # one request per connection: it can't move on to another host
    assert proxy.blocked == []


def test_proxy_tunnels_connect_to_an_allowed_host(local_site):
    with DomainProxy(["localhost"]) as proxy:
        reply = _ask(
            proxy,
            f"CONNECT localhost:{local_site} HTTP/1.1\r\nHost: localhost\r\n\r\n"
            f"GET /tunnel HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n".encode(),
        )
    assert reply.startswith(b"HTTP/1.1 200 Connection established")
    assert b"hello /tunnel" in reply


def test_proxy_refuses_and_reports_other_hosts(local_site):
    with DomainProxy(["github.com"]) as proxy:
        connect = _ask(proxy, b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com\r\n\r\n")
        plain = _ask(proxy, f"GET http://localhost:{local_site}/ HTTP/1.1\r\n\r\n".encode())
        evil = _ask(proxy, b"CONNECT github.com.evil.net:443 HTTP/1.1\r\n\r\n")
    for reply in (connect, plain, evil):
        assert reply.startswith(b"HTTP/1.1 403")
    assert proxy.blocked == ["example.com", "localhost", "github.com.evil.net"]
    note = proxy.blocked_note()
    assert "example.com" in note and "--shell-allow-domain" in note


def test_proxy_refuses_an_allowed_name_that_resolves_to_loopback(monkeypatch):
    monkeypatch.setattr(netfilter, "_upstream_proxy", lambda scheme, host: None)
    with DomainProxy(["localhost"]) as proxy:
        reply = _ask(proxy, b"CONNECT localhost:8765 HTTP/1.1\r\n\r\n")
    assert reply.startswith(b"HTTP/1.1 403")
    assert b"local address" in reply


def test_forbidden_addresses():
    for address in ("127.0.0.1", "::1", "169.254.169.254", "0.0.0.0", "::ffff:127.0.0.1", "fe80::1%eth0"):
        assert netfilter._forbidden_address(address), address
    for address in ("140.82.112.3", "10.0.0.5", "2606:50c0:8000::153"):
        assert not netfilter._forbidden_address(address), address


def test_proxy_chains_through_quarks_own_proxy(local_site, monkeypatch):
    """Behind a company proxy (HTTPS_PROXY for Quark itself), CONNECT goes through it."""
    seen = []

    def upstream_server(listener):
        conn, _ = listener.accept()
        head = b""
        while b"\r\n\r\n" not in head:
            head += conn.recv(4096)
        seen.append(head)
        target = socket.create_connection(("127.0.0.1", local_site))
        conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
        netfilter._pipe(conn, target)
        conn.close()
        target.close()

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    threading.Thread(target=upstream_server, args=(listener,), daemon=True).start()
    port = listener.getsockname()[1]
    monkeypatch.setattr(netfilter, "_upstream_proxy", lambda scheme, host: ("127.0.0.1", port, "Basic dTpw"))
    with DomainProxy(["pypi.org"]) as proxy:
        reply = _ask(
            proxy,
            b"CONNECT pypi.org:443 HTTP/1.1\r\n\r\nGET /via HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n",
        )
    assert b"hello /via" in reply
    assert seen and seen[0].startswith(b"CONNECT pypi.org:443 HTTP/1.1")
    assert b"Proxy-Authorization: Basic dTpw" in seen[0]


def test_upstream_proxy_reads_the_environment(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://user:p%40ss@corp.proxy:8080")
    monkeypatch.setenv("NO_PROXY", "internal.example")
    for name in ("https_proxy", "no_proxy", "http_proxy", "HTTP_PROXY"):
        monkeypatch.delenv(name, raising=False)
    host, port, auth = netfilter._upstream_proxy("https", "pypi.org")
    assert (host, port) == ("corp.proxy", 8080)
    import base64

    assert base64.b64decode(auth.split()[1]) == b"user:p@ss"
    assert netfilter._upstream_proxy("https", "git.internal.example") is None


def test_proxy_cleans_up_its_socket_folder():
    proxy = DomainProxy(["github.com"], unix=True).start()
    folder = proxy.directory
    assert os.path.exists(proxy.socket_path)
    assert (os.stat(folder).st_mode & 0o777) == 0o700
    proxy.close()
    assert not os.path.exists(folder)


# -- sandbox wiring ---------------------------------------------------------------------------


def test_bwrap_argv_with_domain_filter(tmp_path):
    proxy = DomainProxy(["github.com"], unix=True).start()
    try:
        argv = build_sandboxed_argv("/usr/bin/bwrap", "curl https://github.com", tmp_path, proxy=proxy)
    finally:
        proxy.close()
    assert "--unshare-net" in argv
    i = argv.index(proxy.directory)
    assert argv[i - 1] == "--bind" and argv[i + 1] == proxy.directory
    assert ["--setenv", "HTTPS_PROXY", f"http://127.0.0.1:{BRIDGE_PORT}"] == argv[argv.index("HTTPS_PROXY") - 1 : argv.index("HTTPS_PROXY") + 2]
    tail = argv[argv.index("--die-with-parent") + 1 :]
    assert tail[1:4] == ["-I", "-S", "-c"]
    assert tail[-3:] == [str(BRIDGE_PORT), proxy.socket_path, "curl https://github.com"]
    # The bridge's own options come before the command.
    assert argv.index("--chdir") < argv.index("--die-with-parent")


def test_network_off_wins_over_the_domain_filter(tmp_path):
    proxy = DomainProxy(["github.com"], unix=True).start()
    try:
        argv = build_sandboxed_argv("/usr/bin/bwrap", "ls", tmp_path, network=False, proxy=proxy)
        profile = seatbelt_profile(network=False, proxy=proxy)
    finally:
        proxy.close()
    assert argv[-3:] == ["sh", "-c", "ls"] and argv.count("--unshare-net") == 1
    assert "localhost:" not in profile


def test_seatbelt_with_domain_filter_allows_only_the_proxy_port(tmp_path):
    proxy = DomainProxy(["github.com"], unix=False).start()
    try:
        argv = build_seatbelt_argv("/usr/bin/sandbox-exec", "curl x", tmp_path, proxy=proxy)
    finally:
        proxy.close()
    profile = argv[argv.index("-p") + 1]
    assert "(deny network*)" in profile
    assert f'(allow network-outbound (remote ip "localhost:{proxy.port}"))' in profile
    assert argv[argv.index("/usr/bin/env") + 1 :][-3:] == ["sh", "-c", "curl x"]
    assert f"HTTPS_PROXY=http://127.0.0.1:{proxy.port}" in argv


def test_run_shell_with_domains_implies_sandbox_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.tools.shell.find_sandbox", lambda: ("bwrap", "/usr/bin/bwrap"))
    tool = RunShellTool(tmp_path, confirm=lambda c: True, allow_domains=["@python"])
    assert tool.sandbox
    assert "pypi.org" in tool.description and "Other hosts are refused" in tool.description
    off = RunShellTool(tmp_path, confirm=lambda c: True, network=False, allow_domains=["github.com"])
    assert off.allow_domains == [] and "No network access" in off.description


def test_run_shell_with_domains_refuses_without_a_sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.tools.shell.find_sandbox", lambda: None)
    ran = []
    monkeypatch.setattr("quark.tools.shell.subprocess.Popen", lambda *a, **k: ran.append(a))
    out = RunShellTool(tmp_path, confirm=lambda c: True, allow_domains=["github.com"]).run(command="curl x")
    assert out == netfilter.DOMAINS_UNAVAILABLE_ERROR
    assert ran == []


def test_run_shell_with_domains_refuses_when_no_python_for_the_bridge(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.tools.shell.find_sandbox", lambda: ("bwrap", "/usr/bin/bwrap"))
    monkeypatch.setattr(netfilter, "bridge_python", lambda: None)
    out = RunShellTool(tmp_path, confirm=lambda c: True, allow_domains=["github.com"]).run(command="curl x")
    assert out == netfilter.DOMAINS_UNAVAILABLE_ERROR


def test_registry_passes_the_domains_to_run_shell(tmp_path):
    from quark.tools import default_registry

    registry = default_registry(workspace=tmp_path, allow_shell=True, shell_allow_domains=["github.com"])
    tool = registry.get("run_shell")
    assert tool.allow_domains == ["github.com"]


# -- for real, inside bubblewrap -------------------------------------------------------------


def _bwrap_works() -> bool:
    if not sys.platform.startswith("linux") or not shutil.which("bwrap"):
        return False
    probe = subprocess.run(
        ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--unshare-net", "true"], capture_output=True
    )
    return probe.returncode == 0


needs_bwrap = pytest.mark.skipif(not _bwrap_works(), reason="needs a working bubblewrap")


@needs_bwrap
def test_real_sandbox_reaches_an_allowed_host_and_not_another(tmp_path, local_site, monkeypatch):
    """Inside bwrap, Python's urllib (which follows HTTP_PROXY) reaches the allowed host
    through the bridge and the proxy, gets 403 for any other, and a direct connection
    that skips the proxy has no network at all."""
    # "site.test" stands for a real site: the proxy resolves it to the local server. (Inside the
    # sandbox, localhost is the sandbox's own loopback and skips the proxy, as NO_PROXY says.)
    real_getaddrinfo = socket.getaddrinfo
    monkeypatch.setattr(
        netfilter.socket,
        "getaddrinfo",
        lambda host, *a, **k: real_getaddrinfo("127.0.0.1" if host == "site.test" else host, *a, **k),
    )
    workspace = tmp_path / "ws"
    workspace.mkdir()
    python = os.path.realpath(sys.executable)
    fetch = (
        f"{python} -I -c \"import urllib.request,sys\n"
        "try: print(urllib.request.urlopen(sys.argv[1], timeout=10).read().decode())\n"
        "except Exception as e: print('FAILED', e)\" "
    )
    tool = RunShellTool(workspace, confirm=lambda c: True, allow_domains=["site.test"])
    allowed = tool.run(command=fetch + f"http://site.test:{local_site}/inside")
    assert "hello /inside" in allowed, allowed
    assert "[exit code 0]" in allowed

    other = RunShellTool(workspace, confirm=lambda c: True, allow_domains=["github.com"])
    refused = other.run(command=fetch + f"http://site.test:{local_site}/inside")
    assert "FAILED" in refused and "403" in refused, refused
    assert "[network: blocked site.test" in refused

    direct = (
        f"{python} -I -c \"import socket\n"
        f"try: socket.create_connection(('127.0.0.1', {local_site}), timeout=3); print('CONNECTED')\n"
        "except OSError as e: print('NO NETWORK', e)\""
    )
    out = tool.run(command=direct)
    assert "NO NETWORK" in out and "CONNECTED" not in out, out


@needs_bwrap
def test_real_sandbox_keeps_exit_code_and_output(tmp_path, monkeypatch):
    monkeypatch.setattr(netfilter, "_upstream_proxy", lambda scheme, host: None)
    tool = RunShellTool(tmp_path, confirm=lambda c: True, allow_domains=["github.com"])
    out = tool.run(command="echo out; echo err >&2; exit 3")
    assert [line for line in out.splitlines() if line] == ["out", "err", "[exit code 3]"]


# -- Telegram /sh follows the same rule -------------------------------------------------------


def test_telegram_sh_refuses_with_domains_and_no_sandbox(tmp_path, monkeypatch):
    from test_telegram import make_bridge, run_until

    monkeypatch.setenv("QUARK_SHELL_MODE", "auto")
    monkeypatch.setenv("QUARK_SHELL_ALLOW_DOMAINS", "github.com")
    monkeypatch.setattr("quark.tools.shell.find_sandbox", lambda: None)
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [])
    api.push_text("/sh echo filtered")
    run_until(bridge, api, lambda: any("some domains" in s for s in api.sent()))
    assert not any("exit=" in s for s in api.sent())


@needs_bwrap
def test_telegram_sh_runs_behind_the_filter_and_reports_blocked_hosts(tmp_path, monkeypatch):
    from test_telegram import make_bridge, run_until

    monkeypatch.setenv("QUARK_SHELL_MODE", "auto")
    monkeypatch.setenv("QUARK_SHELL_ALLOW_DOMAINS", "github.com")
    python = os.path.realpath(sys.executable)
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [])
    api.push_text(
        f"/sh {python} -I -c \"import urllib.request\ntry: urllib.request.urlopen('https://example.com', timeout=5)\n"
        "except Exception as e: print('FAILED', e)\""
    )
    run_until(bridge, api, lambda: any("exit=" in s for s in api.sent()), timeout=20)
    reply = next(s for s in api.sent() if "exit=" in s)
    assert "FAILED" in reply and "403" in reply
    assert "[network: blocked example.com" in reply
