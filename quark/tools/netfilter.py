"""Network filtered by domain for run_shell (--shell-allow-domain).

Between all (--shell-network on) and nothing (--shell-network off): a sandboxed
command can reach only the domains on a list, such as the package registries
and the git host. It works like the corporate proxies most tools already know:

- The command runs in the sandbox with no network of its own (bwrap
  `--unshare-net` on Linux; on macOS Seatbelt denies every connection except to
  one local port).
- Quark runs a small HTTP proxy outside the sandbox for the length of the
  command. It answers CONNECT (HTTPS, git, ssh-over-https…) and plain HTTP
  requests, and lets through only those whose host is on the list. Anything
  else gets `403` and is reported back with the command's output.
- Inside the sandbox, HTTP_PROXY/HTTPS_PROXY (and the npm/yarn spellings) point
  at that proxy. On Linux the proxy is a Unix socket bound into the sandbox, and
  a tiny bridge in the sandbox's own loopback turns it back into a TCP port.

A program that ignores the proxy variables simply has no network: the filter
fails closed. Names are matched, not addresses, so the proxy resolves them
itself and refuses loopback and link-local answers (an allowed name pointing at
127.0.0.1 would otherwise reach services on the host, quark web included). If
Quark itself runs behind a proxy (HTTPS_PROXY in its own environment, as in
many companies), allowed connections are chained through it.
"""

from __future__ import annotations

import base64
import ipaddress
import os
import select
import shutil
import socket
import sys
import tempfile
import threading
import urllib.parse

# Lists of domains by need, usable by name with an @ in front: --shell-allow-domain @python.
PRESETS: dict[str, tuple[str, ...]] = {
    "python": ("pypi.org", "files.pythonhosted.org", "pythonhosted.org"),
    "node": ("registry.npmjs.org", "registry.yarnpkg.com", "npmjs.com"),
    "github": ("github.com", "githubusercontent.com", "ghcr.io"),
    "gitlab": ("gitlab.com",),
    "rust": ("crates.io", "rust-lang.org"),
    "go": ("proxy.golang.org", "sum.golang.org", "golang.org", "go.dev"),
}
PRESETS["dev"] = tuple(dict.fromkeys(d for name in ("python", "node", "github", "gitlab", "rust", "go") for d in PRESETS[name]))

# The port the bridge listens on inside the sandbox's own loopback (nothing else is there).
BRIDGE_PORT = 3128
# Request heads bigger than this are refused: a proxy request line plus headers is small.
MAX_HEAD = 64 * 1024
CONNECT_TIMEOUT = 15

DOMAINS_UNAVAILABLE_ERROR = (
    "Error: command not run: run_shell's network is limited to some domains "
    "(--shell-allow-domain), but no sandbox is available here to enforce it (bubblewrap "
    "'bwrap' on Linux, sandbox-exec on macOS). Install bubblewrap, or drop the domain list."
)


class DomainListError(ValueError):
    pass


def normalize_domains(entries) -> list[str]:
    """The allowed hosts from user input: presets (@python, @dev…) expanded, lowercased,
    without schemes, paths, ports or trailing dots, duplicates dropped. Entries may be
    separated by commas or spaces. Raises DomainListError for an unknown preset, a bare
    `*`, or something that isn't a host name or IP address."""
    if isinstance(entries, str):
        entries = [entries]
    result: list[str] = []
    for entry in entries or []:
        for raw in str(entry).replace(",", " ").split():
            if raw.startswith("@"):
                preset = PRESETS.get(raw[1:].lower())
                if preset is None:
                    known = ", ".join("@" + name for name in sorted(PRESETS))
                    raise DomainListError(f"Unknown domain list '{raw}'; use one of: {known}")
                result.extend(preset)
                continue
            host = raw.strip().lower()
            if "://" in host:
                host = urllib.parse.urlsplit(host).hostname or ""
            host = host.split("/", 1)[0]
            wildcard = host.startswith("*.")
            if wildcard:
                host = host[2:]
            if host.startswith("[") and "]" in host:
                host = host[1 : host.index("]")]
            elif host.count(":") == 1:
                host = host.split(":", 1)[0]
            host = host.rstrip(".")
            if not host or host == "*" or not _valid_host(host):
                raise DomainListError(f"Not a domain: '{raw}' (use a name such as github.com)")
            result.append(host)
    return list(dict.fromkeys(result))


def _valid_host(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    labels = host.split(".")
    return all(label and len(label) <= 63 and all(c.isalnum() or c == "-" for c in label) for label in labels)


def _clean_host(host: str) -> str:
    host = host.strip().lower().rstrip(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    return host


def host_allowed(host: str, allowed: list[str]) -> bool:
    """Whether `host` is on the list: the name itself or any name under it
    (github.com allows api.github.com too). IP addresses only match exactly."""
    host = _clean_host(host)
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return host in allowed
    except ValueError:
        pass
    return any(host == domain or host.endswith("." + domain) for domain in allowed)


def _forbidden_address(address: str) -> bool:
    """Addresses an allowed name must never lead to: the host's own loopback, link-local
    (cloud metadata at 169.254.169.254) and the unspecified/multicast ranges."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast


def _split_host_port(target: str, default_port: int) -> tuple[str, int]:
    if target.startswith("["):
        host, _, rest = target[1:].partition("]")
        port = rest[1:] if rest.startswith(":") else ""
    elif target.count(":") == 1:
        host, port = target.split(":", 1)
    else:
        host, port = target, ""
    return host, int(port) if port else default_port


def _upstream_proxy(scheme: str, host: str) -> tuple[str, int, str | None] | None:
    """Quark's own proxy for `scheme` (from HTTPS_PROXY/HTTP_PROXY and NO_PROXY), as
    (host, port, Proxy-Authorization value), or None to connect directly."""
    import urllib.request  # here, not at start: it costs more than the rest of this module

    try:
        if urllib.request.proxy_bypass(host):
            return None
    except Exception:
        pass
    url = urllib.request.getproxies().get(scheme)
    if not url:
        return None
    parts = urllib.parse.urlsplit(url if "://" in url else "http://" + url)
    if parts.scheme not in ("http", "") or not parts.hostname:
        return None  # socks or https proxies aren't chained; connect directly
    auth = None
    if parts.username:
        user = urllib.parse.unquote(parts.username)
        password = urllib.parse.unquote(parts.password or "")
        auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
    return parts.hostname, parts.port or 80, auth


class _Refused(Exception):
    def __init__(self, status: str, reason: str):
        super().__init__(reason)
        self.status = status
        self.reason = reason


def _connect_direct(host: str, port: int) -> socket.socket:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise _Refused("502 Bad Gateway", f"could not resolve {host}: {exc}") from exc
    if any(_forbidden_address(info[4][0]) for info in infos):
        raise _Refused("403 Forbidden", f"{host} resolves to a local address")
    last: Exception | None = None
    for family, kind, proto, _, address in infos:
        sock = socket.socket(family, kind, proto)
        sock.settimeout(CONNECT_TIMEOUT)
        try:
            sock.connect(address)
            sock.settimeout(None)
            return sock
        except OSError as exc:
            last = exc
            sock.close()
    raise _Refused("502 Bad Gateway", f"could not connect to {host}:{port}: {last}")


def _read_head(sock: socket.socket) -> tuple[bytes, bytes]:
    """The request head (up to the blank line) and whatever arrived after it."""
    data = b""
    while b"\r\n\r\n" not in data:
        if len(data) > MAX_HEAD:
            raise _Refused("431 Request Header Fields Too Large", "request head too large")
        chunk = sock.recv(8192)
        if not chunk:
            raise ConnectionError("closed before the request was complete")
        data += chunk
    head, _, rest = data.partition(b"\r\n\r\n")
    return head + b"\r\n\r\n", rest


def _pipe(a: socket.socket, b: socket.socket) -> None:
    """Copy bytes both ways until either side closes."""
    sockets = [a, b]
    try:
        while True:
            readable, _, _ = select.select(sockets, [], [], 300)
            if not readable:
                return
            for sock in readable:
                data = sock.recv(65536)
                if not data:
                    return
                (b if sock is a else a).sendall(data)
    except OSError:
        return


class DomainProxy:
    """The proxy for one command: listens on a Unix socket (Linux) or on a local TCP port
    (macOS), lets through only the allowed hosts and records the ones it refused."""

    def __init__(self, allowed: list[str], unix: bool | None = None):
        self.allowed = list(allowed)
        self.unix = (sys.platform not in ("darwin", "win32")) if unix is None else unix
        self.blocked: list[str] = []
        self.socket_path: str | None = None
        self.port: int | None = None
        self._dir: str | None = None
        self._server: socket.socket | None = None
        self._lock = threading.Lock()
        self._closed = threading.Event()

    # -- lifecycle -------------------------------------------------------------------------

    def start(self) -> "DomainProxy":
        if self.unix:
            # A private folder of its own; bound into the sandbox, so not under /tmp's tmpfs
            # concerns (the bind goes on top), and nobody else on the machine can connect.
            self._dir = tempfile.mkdtemp(prefix="quark-net-")
            if len(os.path.join(self._dir, "proxy.sock")) > 100 and os.path.isdir("/tmp"):
                # A Unix socket's path can't be longer than about 104 bytes (macOS), and a
                # long TMPDIR goes past it: /tmp is short.
                os.rmdir(self._dir)
                self._dir = tempfile.mkdtemp(prefix="quark-net-", dir="/tmp")
            os.chmod(self._dir, 0o700)
            self.socket_path = os.path.join(self._dir, "proxy.sock")
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(self.socket_path)
        else:
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            server.bind(("127.0.0.1", 0))
            self.port = server.getsockname()[1]
        server.listen(64)
        self._server = server
        threading.Thread(target=self._accept_loop, name="quark-net-proxy", daemon=True).start()
        return self

    def close(self) -> None:
        self._closed.set()
        if self._server is not None:
            try:
                self._server.close()
            except OSError:
                pass
        if self._dir:
            shutil.rmtree(self._dir, ignore_errors=True)

    def __enter__(self) -> "DomainProxy":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.close()

    @property
    def directory(self) -> str | None:
        return self._dir

    def blocked_note(self) -> str:
        """A line for the command's output naming the hosts that were refused, or ''."""
        if not self.blocked:
            return ""
        hosts = ", ".join(self.blocked)
        return (
            f"[network: blocked {hosts}: not in the allowed domains. "
            "The user can allow it with --shell-allow-domain.]"
        )

    # -- serving ---------------------------------------------------------------------------

    def _accept_loop(self) -> None:
        assert self._server is not None
        while not self._closed.is_set():
            try:
                client, _ = self._server.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _record_blocked(self, host: str) -> None:
        with self._lock:
            if host not in self.blocked:
                self.blocked.append(host)

    def _handle(self, client: socket.socket) -> None:
        upstream: socket.socket | None = None
        try:
            client.settimeout(30)
            head, rest = _read_head(client)
            client.settimeout(None)
            request_line = head.split(b"\r\n", 1)[0].decode("latin-1")
            parts = request_line.split()
            if len(parts) != 3:
                raise _Refused("400 Bad Request", "malformed request")
            method, target, version = parts
            if method.upper() == "CONNECT":
                host, port = _split_host_port(target, 443)
                upstream = self._open(host, port, "https", f"{_clean_host(host)}:{port}")
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                if rest:
                    upstream.sendall(rest)
            else:
                url = urllib.parse.urlsplit(target)
                if url.scheme != "http" or not url.hostname:
                    raise _Refused("400 Bad Request", "only http:// URLs and CONNECT are proxied")
                host, port = url.hostname, url.port or 80
                proxy = _upstream_proxy("http", host) if host_allowed(host, self.allowed) else None
                upstream = self._open(host, port, "http", None)
                if proxy is None:
                    path = urllib.parse.urlunsplit(("", "", url.path or "/", url.query, ""))
                    head = _origin_form(head, f"{method} {path} {version}")
                upstream.sendall(head + rest)
            _pipe(client, upstream)
        except _Refused as refused:
            try:
                body = f"Quark: {refused.reason}\n".encode()
                client.sendall(
                    f"HTTP/1.1 {refused.status}\r\nContent-Type: text/plain\r\n"
                    f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body
                )
            except OSError:
                pass
        except (OSError, ConnectionError, ValueError, UnicodeError):
            pass
        finally:
            for sock in (client, upstream):
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass

    def _open(self, host: str, port: int, scheme: str, connect_target: str | None) -> socket.socket:
        """A connection to host:port if it's allowed: direct, or through Quark's own proxy.
        For CONNECT (connect_target set) a chained proxy gets its own CONNECT first."""
        clean = _clean_host(host)
        if not host_allowed(clean, self.allowed):
            self._record_blocked(clean)
            raise _Refused("403 Forbidden", f"{clean} is not in the allowed domains (--shell-allow-domain)")
        proxy = _upstream_proxy(scheme, clean)
        if proxy is None:
            return _connect_direct(clean, port)
        proxy_host, proxy_port, auth = proxy
        try:
            sock = socket.create_connection((proxy_host, proxy_port), timeout=CONNECT_TIMEOUT)
        except OSError as exc:
            raise _Refused("502 Bad Gateway", f"could not reach the upstream proxy: {exc}") from exc
        if connect_target is None:
            sock.settimeout(None)
            return sock
        target = f"[{clean}]:{port}" if ":" in clean else f"{clean}:{port}"
        request = f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n"
        if auth:
            request += f"Proxy-Authorization: {auth}\r\n"
        sock.sendall((request + "\r\n").encode())
        try:
            head, extra = _read_head(sock)
        except (OSError, ConnectionError) as exc:
            sock.close()
            raise _Refused("502 Bad Gateway", f"upstream proxy closed: {exc}") from exc
        status_line = head.split(b"\r\n", 1)[0]
        status = status_line.split()
        if len(status) < 2 or status[1] != b"200" or extra:
            sock.close()
            shown = status_line.decode("latin-1")
            raise _Refused("502 Bad Gateway", f"upstream proxy refused {target}: {shown}")
        sock.settimeout(None)
        return sock


def _origin_form(head: bytes, request_line: str) -> bytes:
    """The request head for a direct connection: origin-form request line, no proxy headers,
    and one request per connection so it can't move on to another host."""
    lines = head.decode("latin-1").split("\r\n")
    kept = [request_line]
    for line in lines[1:]:
        if not line:
            continue
        name = line.split(":", 1)[0].strip().lower()
        if name in ("proxy-connection", "proxy-authorization", "connection", "keep-alive"):
            continue
        kept.append(line)
    kept.append("Connection: close")
    return ("\r\n".join(kept) + "\r\n\r\n").encode("latin-1")


# -- inside the sandbox ----------------------------------------------------------------------

# Run by the sandbox's Python before the command: listens on the sandbox's own loopback and
# hands every connection to the proxy's Unix socket, then runs the command and exits with its
# status. Standard library only, and silent, so the command's output is untouched.
BRIDGE_SCRIPT = r"""
import os, select, signal, socket, subprocess, sys, threading
port, path, command = int(sys.argv[1]), sys.argv[2], sys.argv[3]
server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind(("127.0.0.1", port))
server.listen(64)
def pipe(a, b):
    try:
        while True:
            for s in select.select([a, b], [], [])[0]:
                data = s.recv(65536)
                if not data:
                    return
                (b if s is a else a).sendall(data)
    except OSError:
        pass
    finally:
        a.close(); b.close()
def serve():
    while True:
        try:
            client, _ = server.accept()
            upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            upstream.connect(path)
        except OSError:
            try: client.close()
            except Exception: pass
            continue
        threading.Thread(target=pipe, args=(client, upstream), daemon=True).start()
threading.Thread(target=serve, daemon=True).start()
child = subprocess.Popen(["sh", "-c", command])
for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(sig, lambda s, f: child.send_signal(s))
code = child.wait()
sys.stdout.flush()
os._exit(code if code >= 0 else 128 - code)
"""


def bridge_python() -> str | None:
    """A Python interpreter the sandbox can run (the real file, since a virtualenv under /tmp
    is hidden there). None for a frozen Quark with no python3 on the machine."""
    if not getattr(sys, "frozen", False) and sys.executable:
        return os.path.realpath(sys.executable)
    found = shutil.which("python3")
    return os.path.realpath(found) if found else None


def proxy_env(url: str) -> dict[str, str]:
    """Environment for the sandboxed command: every common spelling of the proxy settings
    pointed at the filter (and Quark's own proxy, unreachable from there, out of the way)."""
    env = {}
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
                 "npm_config_proxy", "npm_config_https_proxy", "YARN_HTTP_PROXY", "YARN_HTTPS_PROXY",
                 "GLOBAL_AGENT_HTTP_PROXY", "GLOBAL_AGENT_HTTPS_PROXY", "DOCKER_HTTP_PROXY", "DOCKER_HTTPS_PROXY"):
        env[name] = url
    for name in ("ALL_PROXY", "all_proxy"):
        env[name] = url
    for name in ("NO_PROXY", "no_proxy", "GLOBAL_AGENT_NO_PROXY", "npm_config_noproxy", "YARN_NO_PROXY"):
        env[name] = "localhost,127.0.0.1,::1"
    return env


def bwrap_filter_args(proxy: DomainProxy, command: str) -> tuple[list[str], list[str]] | None:
    """For bwrap: the extra options (bind the proxy's folder, proxy variables) and the argv
    to run inside in place of `sh -c command`. None if there's no Python to run the bridge."""
    python = bridge_python()
    if python is None or proxy.socket_path is None or proxy.directory is None:
        return None
    options = ["--unshare-net", "--bind", proxy.directory, proxy.directory]
    for name, value in proxy_env(f"http://127.0.0.1:{BRIDGE_PORT}").items():
        options += ["--setenv", name, value]
    inner = [python, "-I", "-S", "-c", BRIDGE_SCRIPT, str(BRIDGE_PORT), proxy.socket_path, command]
    return options, inner


def seatbelt_filter_rules(proxy: DomainProxy) -> list[str]:
    """For Seatbelt: no network except to the proxy's local port."""
    return [
        "(deny network*)",
        f'(allow network-outbound (remote ip "localhost:{proxy.port}"))',
    ]


def seatbelt_env_prefix(proxy: DomainProxy) -> list[str]:
    """`env NAME=value …` for sandbox-exec, which has no option of its own to set variables."""
    url = f"http://127.0.0.1:{proxy.port}"
    return ["/usr/bin/env", *(f"{k}={v}" for k, v in proxy_env(url).items())]


def describe(allowed: list[str]) -> str:
    shown = ", ".join(allowed[:12]) + (f" and {len(allowed) - 12} more" if len(allowed) > 12 else "")
    return (
        f" Network only through a proxy to these domains (and their subdomains): {shown}. "
        "Other hosts are refused."
    )


def is_supported(sandbox: tuple[str, str] | None) -> bool:
    if sandbox is None:
        return False
    if sandbox[0] == "bwrap":
        return bridge_python() is not None and hasattr(socket, "AF_UNIX")
    if sandbox[0] == "windows":
        # Only with the accounts of `quark sandbox setup`: the offline one has no network but
        # loopback, where the proxy listens.
        from .winusers import configured

        return configured()
    return sandbox[0] == "seatbelt"


__all__ = [
    "PRESETS",
    "DOMAINS_UNAVAILABLE_ERROR",
    "DomainListError",
    "DomainProxy",
    "normalize_domains",
    "host_allowed",
    "bwrap_filter_args",
    "seatbelt_filter_rules",
    "seatbelt_env_prefix",
    "describe",
    "is_supported",
]
