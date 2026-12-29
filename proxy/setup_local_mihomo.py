#!/usr/bin/env python3
"""Turnkey 24/7 headless Clash (`mihomo`) setup, user-space supervisor, DNS sync & health-check utility.

Designed for:
1. Sticky single-region exit routing (default: Japan 1x IEPL, strictly excluding HK/RU/high-multiplier nodes)
   so Google/OpenAI region affinity is preserved (`tolerance: 300ms`, `interval: 1800s`).
2. Automatic inheritance & 15-minute sync of subscription-private `hosts:` and `dns.nameserver-policy:`
   (e.g. private TCP DNS `tcp://<hash>.resolver.invalid:8080` used to resolve hidden `*.provider.invalid` IEPL entries),
   automatically chained via `#HPC-GATEWAY` (`192.0.2.80:3128`) when running on firewalled HPC login nodes!
3. Shared-account HPC isolation (`daemon_mode = "supervisor"`):
   - Zero `systemd --user` unit files (avoids `Linger=no` termination and shared `$HOME` pollution).
   - Stores `config.yaml` (0600), providers, logs, and supervisor lock/PID strictly inside
     `<WORKSPACE_ROOT>/.isolated-agy/mihomo` (0700), with a built-in 15-min `sync-dns` background thread.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import getpass
import json
import os
import random
import re
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

HUB_ROOT = Path(os.environ.get("AUTO_RESEARCH_HOME") or Path(__file__).resolve().parents[1]).resolve()
sys.path.insert(0, str(HUB_ROOT / "scripts"))
from ar_config import RuntimeProfile, load_cluster_config  # noqa: E402

CLUSTER_CFG, _ = load_cluster_config()
PROFILE = RuntimeProfile(CLUSTER_CFG)
MIHOMO_CFG = CLUSTER_CFG.get("local_mihomo") or {}

CONF_DIR = PROFILE.mihomo_dir
CONF_FILE = CONF_DIR / "config.yaml"
PROVIDER_DIR = CONF_DIR / "providers"
LOG_FILE = CONF_DIR / "mihomo.log"
SUPERVISOR_LOCK = CONF_DIR / "supervisor.lock"
SUPERVISOR_PID_FILE = CONF_DIR / "supervisor.pid"
MIHOMO_PID_FILE = CONF_DIR / "mihomo.pid"

DAEMON_MODE = PROFILE.mihomo_daemon_mode  # "supervisor" | "systemd"
SYSTEMD_USER_DIR = PROFILE.agy_home / ".config" / "systemd" / "user"
SERVICE_NAME = str(MIHOMO_CFG.get("service_name") or f"{PROFILE.owner_tag}-ai-mihomo.service")
SERVICE_FILE = SYSTEMD_USER_DIR / SERVICE_NAME
DNS_SYNC_STEM = SERVICE_NAME.removesuffix(".service") + "-dns-sync"
DNS_SYNC_SERVICE_FILE = SYSTEMD_USER_DIR / f"{DNS_SYNC_STEM}.service"
DNS_SYNC_TIMER_FILE = SYSTEMD_USER_DIR / f"{DNS_SYNC_STEM}.timer"

PROXY_PORT = PROFILE.mihomo_proxy_port
CTRL_PORT = PROFILE.mihomo_ctrl_port
FALLBACK_TUNNEL_PORT = PROFILE.fallback_tunnel_port
UPSTREAM_HTTP_PROXY = str(MIHOMO_CFG.get("upstream_http_proxy") or "").strip()
EXTRA_EXCLUDE_FILTER = str(MIHOMO_CFG.get("extra_exclude_filter") or "").strip()

REGION_PATTERNS: dict[str, str] = {
    "jp": r"(?i)(日本|JP|Japan|东京|大阪|Tokyo|Osaka)",
    "us": r"(?i)(美国|US|United States|America)",
    "sg": r"(?i)(新加坡|狮城|SG|Singapore)",
    "tw": r"(?i)(台湾|台北|TW|Taiwan)",
}

# Strictly block all Antigravity/OpenAI unsupported or geo-restricted regions (HK, RU, CA, EEA/EU, UK, KR, UA, TR, AR, IN, AU)
# plus non-routing info/download/free entries; allow <=2x IEPL dedicated lines (exclude >=3x high-multiplier nodes).
LOW_MULT_EXCLUDE = (
    r"(?i)(香港|HK|俄罗斯|RU|加拿大|CA|Canada|英国|UK|GB|Britain|德国|DE|Germany|法国|FR|France|荷兰|NL|"
    r"韩国|KR|乌克兰|UA|土耳其|TR|阿根廷|AR|印度|IN|澳大利亚|AU|下载专用|免费|剩余|到期|官网|套餐|重置|群|"
    r"x[3-9]|x[1-9][0-9]|[3-9]x|[1-9][0-9]x)"
)

HEALTHCHECK_URL = "https://daily-cloudcode-pa.googleapis.com"
OPENAI_HEALTHCHECK_URL = "https://api.openai.com/v1/models"
MAX_LOG_BYTES = 10 * 1024 * 1024
PAUSE_FLAG_FILE = CONF_DIR / ".manual_stop"


def find_or_stage_mihomo_bin() -> Path | None:
    """Prefer isolated `<personal_bin_dir>/<owner>-mihomo` (prevents shared-UID `pkill -x mihomo` collisions)."""
    owner_prefix = f"{PROFILE.owner_tag}-" if (PROFILE.isolated_mode and PROFILE.owner_tag) else ""
    tagged_bin = PROFILE.personal_bin_dir / f"{owner_prefix}mihomo" if owner_prefix else (PROFILE.personal_bin_dir / "mihomo")
    own_bin = PROFILE.personal_bin_dir / "mihomo"
    explicit = os.environ.get("MIHOMO_BIN", "").strip()
    if explicit and os.path.isfile(explicit) and os.access(explicit, os.X_OK):
        return Path(explicit).resolve()
    if tagged_bin.is_file() and os.access(tagged_bin, os.X_OK):
        return tagged_bin
    if own_bin.is_file() and os.access(own_bin, os.X_OK):
        if PROFILE.isolated_mode and tagged_bin != own_bin:
            try:
                shutil.copy2(own_bin, tagged_bin)
                os.chmod(tagged_bin, 0o700)
                return tagged_bin
            except Exception:
                pass
        return own_bin

    donor_candidates = [
        HUB_ROOT / "vendor" / "mihomo",
        Path(shutil.which("mihomo") or "") if shutil.which("mihomo") else None,
    ]
    real_home = os.environ.get("HPCUSER_REAL_HOME", "").strip()
    if real_home:
        donor_candidates.append(Path(real_home) / ".local" / "bin" / "mihomo")

    for donor in donor_candidates:
        if donor and donor.is_file() and os.access(donor, os.R_OK):
            if PROFILE.isolated_mode:
                try:
                    PROFILE.personal_bin_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                    for target_bin in ({own_bin, tagged_bin}):
                        tmp_dst = PROFILE.personal_bin_dir / f".mihomo.tmp.{os.getpid()}"
                        shutil.copy2(donor, tmp_dst)
                        os.chmod(tmp_dst, 0o700)
                        os.replace(tmp_dst, target_bin)
                    return tagged_bin
                except Exception:
                    if os.access(donor, os.X_OK):
                        return donor
            elif os.access(donor, os.X_OK):
                return donor
    return None


def is_port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def yaml_quote(s: str) -> str:
    escaped = s.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def read_existing_secret_and_url() -> tuple[str | None, str | None]:
    if not CONF_FILE.is_file():
        return None, None
    txt = CONF_FILE.read_text(encoding="utf-8", errors="replace")
    m_sec = re.search(r'^secret:\s*"([^"]+)"', txt, re.M)
    m_prov = re.search(r'proxy-providers:.*?^\s+url:\s*"(https?://[^"]+)"', txt, re.M | re.S)
    if m_prov:
        sub_url = m_prov.group(1)
    else:
        urls = [
            u
            for u in re.findall(r'^\s*url:\s*"(https?://[^"]+)"', txt, re.M)
            if not any(d in u for d in ("gstatic.com", "chatgpt.com", "openai.com", "antigravity.google", "googleapis.com"))
        ]
        sub_url = urls[0] if urls else None
    return (m_sec.group(1) if m_sec else None), sub_url


def parse_upstream_gateway(proxy_url: str) -> tuple[str, int] | None:
    if not proxy_url:
        return None
    u = urllib.parse.urlparse(proxy_url if "://" in proxy_url else f"http://{proxy_url}")
    if u.hostname and u.port:
        return u.hostname, int(u.port)
    return None


def detect_upstream_gateway() -> tuple[str, int] | None:
    """Use configured `upstream_http_proxy`, or auto-detect HPC Squid gateway when direct WAN TCP is blocked."""
    explicit = parse_upstream_gateway(UPSTREAM_HTTP_PROXY)
    if explicit:
        return explicit
    try:
        with socket.create_connection(("223.5.5.5", 443), timeout=1.2):
            return None
    except OSError:
        if is_port_open("192.0.2.80", 3128, timeout=0.8):
            return ("192.0.2.80", 3128)
    return None


def _extract_top_section(yaml_txt: str, key: str) -> list[str]:
    lines = yaml_txt.splitlines()
    out: list[str] = []
    capturing = False
    pat_start = re.compile(rf"^{re.escape(key)}:\s*(#.*)?$")
    pat_other_top = re.compile(r"^[A-Za-z0-9_-]+:\s*")
    for ln in lines:
        if not capturing:
            if pat_start.match(ln):
                capturing = True
                out.append(ln.rstrip())
        else:
            if ln and not ln[0].isspace() and not ln.lstrip().startswith("#") and pat_other_top.match(ln):
                break
            out.append(ln.rstrip())
    while out and not out[-1].strip():
        out.pop()
    return out


def _rewrite_dns_server_for_gateway(srv: str, gw_active: bool) -> str | None:
    """Adapt a single DNS server entry for firewalled HPC nodes where raw WAN UDP/TCP is blocked."""
    val = srv.strip().strip("\"'")
    if not val:
        return None
    if not gw_active:
        return val
    # On login01, raw external UDP/DoT fails except internal/reachable 114.114.114.114 or TCP/HTTPS chained via #HPC-GATEWAY
    if "#" in val:
        return val
    if val.startswith(("tcp://", "https://", "tls://")):
        # Note: Squid 3128 blocks port 853 (DoT), so convert generic public DoT to DoH via #HPC-GATEWAY
        if val.startswith("tls://"):
            return "https://223.5.5.5/dns-query#HPC-GATEWAY"
        return f"{val}#HPC-GATEWAY"
    # Plain IP UDP DNS (e.g. 223.5.5.5 / 8.8.8.8): replace with DoH over HPC-GATEWAY
    return "https://223.5.5.5/dns-query#HPC-GATEWAY"


def extract_provider_dns_block(provider_file: Path, gw: tuple[str, int] | None = None) -> str:
    """Inherit `hosts:` and `dns:` (especially private `nameserver-policy:` resolvers) from provider YAML.

    When `gw` (`HPC-GATEWAY`) is active on a firewalled HPC login node, automatically routes private
    `tcp://...:8080` / `https://...` resolvers in `nameserver-policy` through `#HPC-GATEWAY` so hidden
    IEPL entry domains (such as `+.provider.invalid`) resolve to real entry IPs reliably!
    """
    if gw is None:
        gw = detect_upstream_gateway()
    gw_active = gw is not None

    if gw_active:
        default_dns_lines = [
            "dns:",
            "  enable: true",
            "  ipv6: false",
            "  cache-algorithm: arc",
            "  default-nameserver:",
            "    - 114.114.114.114",
            "  nameserver:",
            '    - "https://223.5.5.5/dns-query#HPC-GATEWAY"',
            '    - "https://1.12.12.12/dns-query#HPC-GATEWAY"',
            '    - "https://doh.pub/dns-query#HPC-GATEWAY"',
        ]
    else:
        default_dns_lines = [
            "dns:",
            "  enable: true",
            "  ipv6: false",
            "  default-nameserver:",
            "    - 223.5.5.5",
            "    - 119.29.29.29",
            "  nameserver:",
            "    - 223.5.5.5",
            "    - 119.29.29.29",
            "    - https://223.5.5.5/dns-query",
            "    - tls://1.12.12.12",
        ]
    default_dns_str = "\n".join(default_dns_lines)

    if not provider_file.is_file():
        return f"# BEGIN_PROVIDER_DNS\n{default_dns_str}\n# END_PROVIDER_DNS"

    txt = provider_file.read_text(encoding="utf-8", errors="replace")
    hosts_lines = _extract_top_section(txt, "hosts")
    dns_lines = _extract_top_section(txt, "dns")
    if not dns_lines:
        body = ("\n".join(hosts_lines) + "\n\n" if hosts_lines else "") + default_dns_str
        return f"# BEGIN_PROVIDER_DNS\n{body}\n# END_PROVIDER_DNS"

    # Extract `nameserver-policy:` mappings specifically (the critical anti-blocking resolver table)
    policy_entries: list[tuple[str, list[str]]] = []
    cur_subkey = ""
    cur_policy_domain = ""
    for ln in dns_lines[1:]:
        stripped = ln.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(ln) - len(ln.lstrip(" "))
        if indent == 2:
            cur_subkey = stripped.split(":", 1)[0].strip()
            cur_policy_domain = ""
            continue
        if cur_subkey == "nameserver-policy":
            if indent == 4 and ":" in stripped and not stripped.startswith("-"):
                k_raw, v_raw = stripped.split(":", 1)
                dom = k_raw.strip().strip("\"'")
                val = v_raw.strip()
                if val.startswith("[") and val.endswith("]"):
                    items = [x.strip().strip("\"'") for x in val[1:-1].split(",") if x.strip()]
                    policy_entries.append((dom, items))
                    cur_policy_domain = ""
                elif val:
                    policy_entries.append((dom, [val.strip("\"'")]))
                    cur_policy_domain = ""
                else:
                    policy_entries.append((dom, []))
                    cur_policy_domain = dom
            elif indent >= 6 and stripped.startswith("-") and cur_policy_domain and policy_entries:
                item = stripped[1:].strip().strip("\"'")
                if item:
                    policy_entries[-1][1].append(item)

    if gw_active:
        cleaned_dns = list(default_dns_lines)
        if hosts_lines:
            cleaned_dns.insert(3, "  use-hosts: true")
        if policy_entries:
            cleaned_dns.append("  nameserver-policy:")
            for dom, servers in policy_entries:
                rewritten: list[str] = []
                for s in servers:
                    rs = _rewrite_dns_server_for_gateway(s, True)
                    if rs and rs not in rewritten:
                        rewritten.append(rs)
                if len(rewritten) == 1:
                    cleaned_dns.append(f"    {yaml_quote(dom)}: {yaml_quote(rewritten[0])}")
                elif len(rewritten) > 1:
                    cleaned_dns.append(f"    {yaml_quote(dom)}:")
                    for rs in rewritten:
                        cleaned_dns.append(f"      - {yaml_quote(rs)}")
    else:
        skip_subkeys = ("enhanced-mode", "fake-ip-range", "fake-ip-filter", "Fake-IP", "listen", "ipv6")
        cleaned_dns = ["dns:", "  enable: true", "  ipv6: false"]
        skip_indented_list = False
        for ln in dns_lines[1:]:
            stripped = ln.strip()
            if not stripped or stripped.startswith("#"):
                continue
            indent = len(ln) - len(ln.lstrip(" "))
            if indent == 2:
                subkey = stripped.split(":", 1)[0].strip()
                if subkey == "enable":
                    skip_indented_list = False
                    continue
                if subkey in skip_subkeys:
                    skip_indented_list = True
                    continue
                skip_indented_list = False
                cleaned_dns.append(ln)
            elif indent > 2 and not skip_indented_list:
                cleaned_dns.append(ln)

    parts = []
    if hosts_lines:
        parts.append("\n".join(hosts_lines))
    parts.append("\n".join(cleaned_dns))
    return "# BEGIN_PROVIDER_DNS\n" + "\n\n".join(parts) + "\n# END_PROVIDER_DNS"


def build_gateway_blocks(gw: tuple[str, int] | None) -> tuple[str, str, str]:
    """Return `(proxies_yaml, provider_extra_yaml, domestic_target)`."""
    if gw is None:
        return "", "", "DIRECT"

    gw_host, gw_port = gw
    proxies_yaml = f"""
proxies:
  - name: "HPC-GATEWAY"
    type: http
    server: {yaml_quote(gw_host)}
    port: {gw_port}
"""
    provider_extra_yaml = """    proxy: "HPC-GATEWAY"
    override:
      dialer-proxy: "HPC-GATEWAY" """
    return proxies_yaml, provider_extra_yaml, "HPC-GATEWAY"


def _build_tcp_dns_a_query(domain: str) -> bytes:
    tid = random.randint(1, 65534)
    header = struct.pack("!HHHHHH", tid, 0x0100, 1, 0, 0, 0)
    qname = b"".join(struct.pack("B", len(lbl)) + lbl.encode("ascii") for lbl in domain.strip(".").split(".")) + b"\x00"
    pkt = header + qname + struct.pack("!HH", 1, 1)
    return struct.pack("!H", len(pkt)) + pkt


def _parse_dns_a_response(resp: bytes) -> list[str]:
    if len(resp) < 12:
        return []
    _, _, qd, an, _, _ = struct.unpack("!HHHHHH", resp[:12])
    off = 12
    for _ in range(qd):
        while off < len(resp) and resp[off] != 0:
            if (resp[off] & 0xC0) == 0xC0:
                off += 2
                break
            off += 1 + resp[off]
        else:
            off += 1
        off += 4
    ips: list[str] = []
    for _ in range(an):
        if off >= len(resp):
            break
        if (resp[off] & 0xC0) == 0xC0:
            off += 2
        else:
            while off < len(resp) and resp[off] != 0:
                off += 1 + resp[off]
            off += 1
        if off + 10 > len(resp):
            break
        rtype, _, _, rdlen = struct.unpack("!HHIH", resp[off : off + 10])
        off += 10
        rdata = resp[off : off + rdlen]
        off += rdlen
        if rtype == 1 and rdlen == 4:
            ips.append(socket.inet_ntoa(rdata))
    return ips


def pre_resolve_provider_entries(provider_file: Path, gw: tuple[str, int] | None = None) -> tuple[Path | None, bool]:
    """Pre-resolve private subscription entry domains (e.g. `*.provider.invalid`) to raw IPv4s in `resolved_sub.yaml`.

    Why: When `dialer-proxy: HPC-GATEWAY` (`type: http`) is active, Mihomo passes raw `server:` hostnames in
    `CONNECT host:port` to the upstream HPC Squid proxy, bypassing Mihomo's `nameserver-policy` private TCP DNS
    and causing Squid public-DNS timeouts. Writing resolved entry IPs into `resolved_sub.yaml` makes Squid connect
    directly to the entry IP in ~10ms with 0% DNS timeout.
    Returns `(resolved_file_or_None, content_changed)`.
    """
    if gw is None:
        gw = detect_upstream_gateway()
    if gw is None or not provider_file.is_file():
        return None, False
    try:
        import yaml  # type: ignore
    except Exception:
        return None, False

    try:
        raw_txt = provider_file.read_text(encoding="utf-8", errors="replace")
        sub_data = yaml.safe_load(raw_txt)
        if not isinstance(sub_data, dict) or not isinstance(sub_data.get("proxies"), list):
            return None, False
        ns_pol = ((sub_data.get("dns") or {}).get("nameserver-policy") or {})
        if not isinstance(ns_pol, dict) or not ns_pol:
            return None, False

        suffix_resolvers: list[tuple[str, str, int]] = []
        for pat_key, val in ns_pol.items():
            candidates = val if isinstance(val, list) else [val]
            suffix = str(pat_key).lstrip("+.").strip()
            for c in candidates:
                m = re.match(r"^tcp://([^:/\s]+):(\d+)", str(c).strip())
                if suffix and m:
                    suffix_resolvers.append((suffix, m.group(1), int(m.group(2))))
                    break
        if not suffix_resolvers:
            return None, False

        domains_by_resolver: dict[tuple[str, int], list[str]] = {}
        for p in sub_data["proxies"]:
            if not isinstance(p, dict):
                continue
            srv = str(p.get("server") or "").strip()
            for suffix, dhost, dport in suffix_resolvers:
                if srv.endswith("." + suffix) or srv == suffix:
                    lst = domains_by_resolver.setdefault((dhost, dport), [])
                    if srv not in lst:
                        lst.append(srv)
                    break
        if not domains_by_resolver:
            return None, False

        resolved_map: dict[str, list[str]] = {}
        all_pool_ips: list[str] = []
        gw_host, gw_port = gw
        for (dhost, dport), doms in domains_by_resolver.items():
            # Query twice across separate TCP DNS sessions so round-robin domestic entry IPs are captured
            for _round in range(2):
                with contextlib.suppress(Exception):
                    with socket.create_connection((gw_host, gw_port), timeout=4.0) as sock:
                        sock.settimeout(4.0)
                        sock.sendall(f"CONNECT {dhost}:{dport} HTTP/1.1\r\nHost: {dhost}:{dport}\r\n\r\n".encode("ascii"))
                        hdr = b""
                        while b"\r\n\r\n" not in hdr:
                            chunk = sock.recv(512)
                            if not chunk:
                                break
                            hdr += chunk
                        if b" 200 " not in hdr.splitlines()[0]:
                            continue
                        for dom in doms:
                            sock.sendall(_build_tcp_dns_a_query(dom))
                            rlen_b = sock.recv(2)
                            if len(rlen_b) < 2:
                                break
                            rlen = struct.unpack("!H", rlen_b)[0]
                            rbuf = b""
                            while len(rbuf) < rlen:
                                part = sock.recv(rlen - len(rbuf))
                                if not part:
                                    break
                                rbuf += part
                            for ip in _parse_dns_a_response(rbuf):
                                cur = resolved_map.setdefault(dom, [])
                                if ip not in cur:
                                    cur.append(ip)
                                if ip not in all_pool_ips:
                                    all_pool_ips.append(ip)

        if not resolved_map:
            return None, False

        # Rank discovered entry IPs by actual Squid CONNECT latency so the lowest-latency local entry IP is primary
        ip_rtt: dict[str, float] = {}
        for ip in all_pool_ips[:4]:
            t0 = time.perf_counter()
            try:
                with socket.create_connection((gw_host, gw_port), timeout=2.0) as s2:
                    s2.settimeout(2.0)
                    s2.sendall(f"CONNECT {ip}:14005 HTTP/1.1\r\nHost: {ip}:14005\r\n\r\n".encode("ascii"))
                    line = s2.recv(128).decode("latin1", errors="replace").splitlines()[0]
                    if " 200 " in line:
                        ip_rtt[ip] = (time.perf_counter() - t0) * 1000.0
            except Exception:
                pass
        ranked_pool = sorted(ip_rtt, key=lambda k: ip_rtt[k]) if ip_rtt else all_pool_ips

        patched = []
        for p in sub_data["proxies"]:
            if isinstance(p, dict):
                srv = str(p.get("server") or "").strip()
                if srv in resolved_map:
                    dom_ips = sorted(resolved_map[srv], key=lambda k: ip_rtt.get(k, 9999.0))
                    # Add top global pool entry IP as secondary domestic entry for multi-entry failover
                    for cand_ip in ranked_pool[:2]:
                        if cand_ip not in dom_ips:
                            dom_ips.append(cand_ip)
                    for idx, ip_val in enumerate(dom_ips[:2]):
                        p_copy = dict(p)
                        p_copy["server"] = ip_val
                        if idx > 0:
                            p_copy["name"] = f"{p['name']} [入口{idx + 1}]"
                        patched.append(p_copy)
                else:
                    patched.append(dict(p))
        out_yaml = yaml.safe_dump({"proxies": patched}, allow_unicode=True, sort_keys=False)
        dst = PROVIDER_DIR / "resolved_sub.yaml"
        old_yaml = dst.read_text(encoding="utf-8", errors="replace") if dst.is_file() else ""
        if out_yaml == old_yaml:
            return dst, False
        tmp = PROVIDER_DIR / "resolved_sub.yaml.tmp"
        tmp.write_text(out_yaml, encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(dst)
        os.chmod(dst, 0o600)
        return dst, True
    except Exception:
        return None, False


def build_sticky_groups_and_rules(
    provider_name: str,
    region: str,
    tolerance_ms: int,
    interval_sec: int,
    cross_region_fallback: bool = False,
    domestic_target: str = "DIRECT",
) -> str:
    reg_pat = REGION_PATTERNS[region]
    region_upper = region.upper()
    eff_exclude = f"{LOW_MULT_EXCLUDE[:-1]}|{EXTRA_EXCLUDE_FILTER})" if EXTRA_EXCLUDE_FILTER else LOW_MULT_EXCLUDE
    if not cross_region_fallback:
        groups_yaml = f"""proxy-groups:
  # Pure sticky pool ({region_upper}, strictly Antigravity+OpenAI supported regions only):
  # - High hysteresis (`tolerance: {tolerance_ms}` ms) + `interval: {interval_sec}` s + `max-failed-times: 5`
  #   prevents frequent node switching; switches ONLY when the current node truly fails or degrades by >{tolerance_ms}ms.
  - name: "AI-PROXY"
    type: url-test
    use:
      - {provider_name}
    filter: '{reg_pat}'
    exclude-filter: '{eff_exclude}'
    url: "{HEALTHCHECK_URL}"
    expected-status: "200-499"
    interval: {interval_sec}
    tolerance: {tolerance_ms}
    max-failed-times: 5
    lazy: false

  - name: "OPENAI-PROXY"
    type: url-test
    use:
      - {provider_name}
    filter: '{reg_pat}'
    exclude-filter: '{eff_exclude}'
    url: "{OPENAI_HEALTHCHECK_URL}"
    expected-status: "200-499"
    interval: {interval_sec}
    tolerance: {tolerance_ms}
    max-failed-times: 5
    lazy: false"""
    else:
        groups_yaml = f"""proxy-groups:
  - name: "AI-PROXY"
    type: fallback
    proxies:
      - "{region_upper}-STICKY"
      - "OVERSEAS-EMERGENCY"
    url: "{HEALTHCHECK_URL}"
    expected-status: "200-499"
    interval: {interval_sec}
    max-failed-times: 5
    lazy: false

  - name: "{region_upper}-STICKY"
    type: url-test
    use:
      - {provider_name}
    filter: '{reg_pat}'
    exclude-filter: '{eff_exclude}'
    url: "{HEALTHCHECK_URL}"
    expected-status: "200-499"
    interval: {interval_sec}
    tolerance: {tolerance_ms}
    max-failed-times: 5
    lazy: false

  - name: "OVERSEAS-EMERGENCY"
    type: url-test
    use:
      - {provider_name}
    filter: '(?i)(日本|JP|台湾|TW|新加坡|SG|美国|US)'
    exclude-filter: '{eff_exclude}'
    url: "{HEALTHCHECK_URL}"
    expected-status: "200-499"
    interval: {interval_sec}
    tolerance: {tolerance_ms}
    max-failed-times: 5
    lazy: true

  - name: "OPENAI-PROXY"
    type: fallback
    proxies:
      - "{region_upper}-OPENAI-STICKY"
      - "OPENAI-EMERGENCY"
    url: "{OPENAI_HEALTHCHECK_URL}"
    expected-status: "200-499"
    interval: {interval_sec}
    max-failed-times: 5
    lazy: false

  - name: "{region_upper}-OPENAI-STICKY"
    type: url-test
    use:
      - {provider_name}
    filter: '{reg_pat}'
    exclude-filter: '{eff_exclude}'
    url: "{OPENAI_HEALTHCHECK_URL}"
    expected-status: "200-499"
    interval: {interval_sec}
    tolerance: {tolerance_ms}
    max-failed-times: 5
    lazy: false

  - name: "OPENAI-EMERGENCY"
    type: url-test
    use:
      - {provider_name}
    filter: '(?i)(日本|JP|台湾|TW|新加坡|SG|美国|US)'
    exclude-filter: '{eff_exclude}'
    url: "{OPENAI_HEALTHCHECK_URL}"
    expected-status: "200-499"
    interval: {interval_sec}
    tolerance: {tolerance_ms}
    max-failed-times: 5
    lazy: true"""

    return f"""{groups_yaml}

rules:
  - IP-CIDR,127.0.0.0/8,DIRECT,no-resolve
  - IP-CIDR,10.0.0.0/8,DIRECT,no-resolve
  - IP-CIDR,172.16.0.0/12,DIRECT,no-resolve
  - IP-CIDR,192.168.0.0/16,DIRECT,no-resolve
  - IP-CIDR,20.0.0.0/8,DIRECT,no-resolve
  - IP-CIDR,99.72.0.0/16,DIRECT,no-resolve
  - DOMAIN-SUFFIX,local,DIRECT
  - DOMAIN-SUFFIX,cn,{domestic_target}
  - DOMAIN-SUFFIX,hf-mirror.com,{domestic_target}
  - DOMAIN-SUFFIX,baidu.com,{domestic_target}
  - DOMAIN-SUFFIX,aliyun.com,{domestic_target}
  - DOMAIN-SUFFIX,aliyuncs.com,{domestic_target}
  - DOMAIN-SUFFIX,tsinghua.edu.cn,{domestic_target}
  - DOMAIN-SUFFIX,ustc.edu.cn,{domestic_target}
  - DOMAIN-SUFFIX,openai.com,OPENAI-PROXY
  - DOMAIN-SUFFIX,chatgpt.com,OPENAI-PROXY
  - DOMAIN-SUFFIX,oaistatic.com,OPENAI-PROXY
  - DOMAIN-SUFFIX,oaiusercontent.com,OPENAI-PROXY
  - MATCH,AI-PROXY
"""


def build_subscription_config(
    sub_url: str,
    secret: str,
    region: str = "jp",
    tolerance_ms: int = 300,
    interval_sec: int = 1800,
    cross_region_fallback: bool = False,
) -> str:
    gw = detect_upstream_gateway()
    main_prov = PROVIDER_DIR / "main_sub.yaml"
    resolved_file, _ = pre_resolve_provider_entries(main_prov, gw)
    dns_section = extract_provider_dns_block(main_prov, gw)
    proxies_yaml, prov_extra, dom_target = build_gateway_blocks(gw)
    active_provider = "resolved_sub" if resolved_file is not None else "main_sub"
    tail = build_sticky_groups_and_rules(active_provider, region, tolerance_ms, interval_sec, cross_region_fallback, dom_target)
    prov_extra_block = f"\n{prov_extra}" if prov_extra else ""
    resolved_provider_block = ""
    if resolved_file is not None:
        res_override = '\n    override:\n      dialer-proxy: "HPC-GATEWAY"' if gw else ""
        resolved_provider_block = f"""
  resolved_sub:
    type: file
    path: ./providers/resolved_sub.yaml{res_override}
    health-check:
      enable: false
"""
    return f"""# Auto-generated 24/7 sticky-{region.upper()} Mihomo config for Antigravity & Codex Auto Research
# Permissions: 0600 (isolated inside {CONF_DIR})

mixed-port: {PROXY_PORT}
allow-lan: false
bind-address: "127.0.0.1"
mode: rule
log-level: warning
ipv6: false
unified-delay: true
external-controller: "127.0.0.1:{CTRL_PORT}"
secret: {yaml_quote(secret)}

profile:
  store-selected: false

{dns_section}
{proxies_yaml}
proxy-providers:
  main_sub:
    type: http
    url: {yaml_quote(sub_url)}
    interval: 43200
    path: ./providers/main_sub.yaml{prov_extra_block}
    header:
      User-Agent:
        - "Wget/1.21.2"
    health-check:
      enable: false{resolved_provider_block}

{tail}"""


def build_local_provider_config(
    local_yaml_rel: str,
    secret: str,
    region: str = "jp",
    tolerance_ms: int = 300,
    interval_sec: int = 1800,
    cross_region_fallback: bool = False,
) -> str:
    gw = detect_upstream_gateway()
    prov_file = (CONF_DIR / local_yaml_rel).resolve()
    dns_section = extract_provider_dns_block(prov_file, gw)
    proxies_yaml, _, dom_target = build_gateway_blocks(gw)
    tail = build_sticky_groups_and_rules("imported_sub", region, tolerance_ms, interval_sec, cross_region_fallback, dom_target)
    file_extra = '\n    override:\n      dialer-proxy: "HPC-GATEWAY"' if gw else ""
    return f"""# Auto-generated 24/7 sticky-{region.upper()} Mihomo config using imported Clash YAML
mixed-port: {PROXY_PORT}
allow-lan: false
bind-address: "127.0.0.1"
mode: rule
log-level: warning
ipv6: false
unified-delay: true
external-controller: "127.0.0.1:{CTRL_PORT}"
secret: {yaml_quote(secret)}

profile:
  store-selected: false

{dns_section}
{proxies_yaml}
proxy-providers:
  imported_sub:
    type: file
    path: {yaml_quote(local_yaml_rel)}{file_extra}
    health-check:
      enable: false

{tail}"""


def write_systemd_unit(mihomo_bin: Path) -> None:
    SYSTEMD_USER_DIR.mkdir(parents=True, exist_ok=True)
    unit = f"""[Unit]
Description=Dedicated 24/7 Mihomo Proxy for Antigravity & Codex Auto Research
After=network-online.target

[Service]
Type=simple
Environment="HTTP_PROXY=" "HTTPS_PROXY=" "http_proxy=" "https_proxy=" "ALL_PROXY=" "all_proxy="
ExecStart={mihomo_bin} -d {CONF_DIR} -f {CONF_FILE}
Restart=always
RestartSec=3
LimitNOFILE=65535

[Install]
WantedBy=default.target
"""
    SERVICE_FILE.write_text(unit, encoding="utf-8")

    py_bin = shutil.which("/usr/bin/python3") or sys.executable
    script_abs = Path(__file__).resolve()
    sync_svc = f"""[Unit]
Description=Sync subscription provider DNS & nameserver-policy into Mihomo config

[Service]
Type=oneshot
ExecStart={py_bin} {script_abs} sync-dns
"""
    sync_tmr = f"""[Unit]
Description=Periodic provider DNS sync for {SERVICE_NAME}

[Timer]
OnBootSec=2min
OnUnitActiveSec=15min
Persistent=true

[Install]
WantedBy=timers.target
"""
    DNS_SYNC_SERVICE_FILE.write_text(sync_svc, encoding="utf-8")
    DNS_SYNC_TIMER_FILE.write_text(sync_tmr, encoding="utf-8")


def controller_request(secret: str, path: str, method: str = "GET", payload: dict | None = None) -> dict:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    headers = {"Authorization": f"Bearer {secret}"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"http://127.0.0.1:{CTRL_PORT}{path}", data=data, headers=headers, method=method)
    with opener.open(req, timeout=8) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def sync_provider_dns(mihomo_bin: Path | None = None, quiet_unchanged: bool = True) -> bool:
    """Sync `hosts:` and `dns.nameserver-policy:` from cached provider YAML into `config.yaml` and hot-reload."""
    if not CONF_FILE.is_file():
        return False
    mihomo_bin = mihomo_bin or find_or_stage_mihomo_bin()
    if not mihomo_bin:
        return False
    cfg_txt = CONF_FILE.read_text(encoding="utf-8", errors="replace")
    prov_file = (CONF_DIR / "./providers/main_sub.yaml").resolve()
    if not prov_file.is_file():
        m_path = re.search(r'^\s+path:\s*"?(\./providers/[^\s"\n]+)"?', cfg_txt, re.M)
        prov_rel = m_path.group(1) if m_path else "./providers/main_sub.yaml"
        prov_file = (CONF_DIR / prov_rel).resolve()
    if not prov_file.is_file():
        return False

    _, resolved_changed = pre_resolve_provider_entries(prov_file)
    if resolved_changed and "resolved_sub:" in cfg_txt:
        sec, _ = read_existing_secret_and_url()
        if sec and is_port_open("127.0.0.1", CTRL_PORT):
            with contextlib.suppress(Exception):
                controller_request(sec, "/providers/proxies/resolved_sub", method="PUT")

    new_block = extract_provider_dns_block(prov_file)
    pat = re.compile(r"# BEGIN_PROVIDER_DNS\n.*?# END_PROVIDER_DNS", re.S)
    m_cur = pat.search(cfg_txt)
    if m_cur and m_cur.group(0) == new_block:
        if not quiet_unchanged:
            print("Provider DNS & nameserver-policy already up to date.")
        return False

    if m_cur:
        updated_cfg = cfg_txt[: m_cur.start()] + new_block + cfg_txt[m_cur.end() :]
    else:
        updated_cfg = re.sub(r"^dns:\n(?:  .*\n)+", new_block + "\n", cfg_txt, count=1, flags=re.M)

    tmp_cfg = CONF_DIR / "config.yaml.tmp"
    tmp_cfg.write_text(updated_cfg, encoding="utf-8")
    os.chmod(tmp_cfg, 0o600)
    val = subprocess.run([str(mihomo_bin), "-t", "-d", str(CONF_DIR), "-f", str(tmp_cfg)], capture_output=True, text=True)
    if val.returncode != 0:
        tmp_cfg.unlink(missing_ok=True)
        print(f"sync-dns validation failed:\n{val.stdout}\n{val.stderr}", file=sys.stderr)
        return False

    tmp_cfg.replace(CONF_FILE)
    os.chmod(CONF_FILE, 0o600)
    sec, _ = read_existing_secret_and_url()
    if sec and is_port_open("127.0.0.1", CTRL_PORT):
        try:
            controller_request(sec, "/configs?force=true", method="PUT", payload={"path": str(CONF_FILE)})
            q_url = urllib.parse.quote(HEALTHCHECK_URL, safe="")
            controller_request(sec, f"/group/AI-PROXY/delay?timeout=5000&url={q_url}")
        except Exception:
            pass
    print("Synced updated provider DNS / nameserver-policy into config.yaml and hot-reloaded Mihomo.")
    return True


def inspect_active_route(secret: str) -> None:
    try:
        leaf = "COMPATIBLE"
        chain = ["AI-PROXY"]
        for _ in range(12):
            top = controller_request(secret, "/proxies/AI-PROXY")
            cur = top.get("now") or ""
            chain = ["AI-PROXY"]
            while cur:
                chain.append(cur)
                sub_info = controller_request(secret, f"/proxies/{urllib.parse.quote(cur, safe='')}")
                nxt = sub_info.get("now")
                if not nxt:
                    hist = sub_info.get("history") or []
                    delay = hist[-1].get("delay") if hist else None
                    leaf = f"{cur!r}" + (f" ({delay} ms)" if delay else "")
                    break
                cur = nxt
            if "COMPATIBLE" not in leaf and len(chain) >= 2:
                break
            time.sleep(0.5)
        route_str = " -> ".join(chain[:-1] + [leaf]) if len(chain) >= 2 else f"AI-PROXY -> {leaf}"
        print(f"Active Sticky Exit: {route_str}")
    except Exception as exc:
        print(f"Controller route query warning: {exc}")


def _read_alive_pid(pid_file: Path, expected_comm_substr: str = "") -> int | None:
    if not pid_file.is_file():
        return None
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        proc_dir = Path("/proc") / str(pid)
        if not proc_dir.exists() or proc_dir.stat().st_uid != os.getuid():
            return None
        if expected_comm_substr:
            cmdline = (proc_dir / "cmdline").read_bytes().decode("utf-8", errors="replace")
            if expected_comm_substr not in cmdline:
                return None
        return pid
    except Exception:
        return None


def _rotate_log_if_needed() -> None:
    try:
        if LOG_FILE.is_file() and LOG_FILE.stat().st_size > MAX_LOG_BYTES:
            bak = CONF_DIR / "mihomo.log.1"
            os.replace(LOG_FILE, bak)
    except Exception:
        pass


def cmd_supervise(args: argparse.Namespace) -> int:
    """Internal detached user-space supervisor loop (replaces shared `systemd --user` + `dns-sync.timer`)."""
    os.umask(0o077)
    CONF_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_fh = SUPERVISOR_LOCK.open("a+", encoding="utf-8")
    try:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return 0

    SUPERVISOR_PID_FILE.write_text(f"{os.getpid()}\n", encoding="utf-8")
    stop_event = threading.Event()
    child: subprocess.Popen | None = None
    mihomo_path = Path(args.mihomo_bin)

    def _handle_stop(signum: int, _frame: object) -> None:
        stop_event.set()
        if child is not None and child.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                child.terminate()

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, _handle_stop)

    def _periodic_dns_sync() -> None:
        # Built-in 15-minute DNS / nameserver-policy sync (replaces systemd timer in isolated mode)
        while not stop_event.wait(900.0):
            try:
                sync_provider_dns(mihomo_path, quiet_unchanged=True)
            except Exception:
                pass

    threading.Thread(target=_periodic_dns_sync, name="mihomo_dns_sync", daemon=True).start()

    env = PROFILE.build_isolated_env()
    for k in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "WS_PROXY",
        "WSS_PROXY",
        "ws_proxy",
        "wss_proxy",
    ):
        env.pop(k, None)

    backoff = 2.0
    try:
        while not stop_event.is_set():
            _rotate_log_if_needed()
            started = time.monotonic()
            with LOG_FILE.open("a", encoding="utf-8") as log_fh:
                os.chmod(LOG_FILE, 0o600)
                child = subprocess.Popen(
                    [str(mihomo_path), "-d", str(CONF_DIR), "-f", str(CONF_FILE)],
                    stdin=subprocess.DEVNULL,
                    stdout=log_fh,
                    stderr=subprocess.STDOUT,
                    env=env,
                    start_new_session=True,
                )
                MIHOMO_PID_FILE.write_text(f"{child.pid}\n", encoding="utf-8")
                rc = child.wait()

            if stop_event.is_set():
                break
            ran_for = time.monotonic() - started
            backoff = 2.0 if ran_for > 30.0 else min(15.0, backoff * 1.5)
            with LOG_FILE.open("a", encoding="utf-8") as log_fh:
                log_fh.write(f"[supervisor] mihomo exited with rc={rc}; restarting in {backoff:.1f}s\n")
            stop_event.wait(backoff)
    finally:
        stop_event.set()
        if child is not None and child.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                child.terminate()
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()
        MIHOMO_PID_FILE.unlink(missing_ok=True)
        SUPERVISOR_PID_FILE.unlink(missing_ok=True)
    return 0


def stop_supervisor_processes() -> None:
    sup_pid = _read_alive_pid(SUPERVISOR_PID_FILE, "setup_local_mihomo.py")
    if sup_pid:
        try:
            os.kill(sup_pid, signal.SIGTERM)
            for _ in range(20):
                if not (Path("/proc") / str(sup_pid)).exists():
                    break
                time.sleep(0.2)
        except ProcessLookupError:
            pass
    mh_pid = _read_alive_pid(MIHOMO_PID_FILE, "mihomo")
    if mh_pid:
        try:
            os.kill(mh_pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def start_user_supervisor(mihomo_bin: Path) -> bool:
    stop_supervisor_processes()
    env = PROFILE.build_isolated_env()
    subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "_supervise", "--mihomo-bin", str(mihomo_bin)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        start_new_session=True,
    )
    for _ in range(30):
        if is_port_open("127.0.0.1", PROXY_PORT):
            return True
        time.sleep(0.4)
    return is_port_open("127.0.0.1", PROXY_PORT)


def hot_reload_or_start(mihomo_bin: Path, old_secret: str | None) -> bool:
    if old_secret and is_port_open("127.0.0.1", CTRL_PORT):
        try:
            controller_request(old_secret, "/configs?force=true", method="PUT", payload={"path": str(CONF_FILE)})
            return True
        except Exception:
            pass

    if DAEMON_MODE == "supervisor":
        return start_user_supervisor(mihomo_bin)

    write_systemd_unit(mihomo_bin)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", SERVICE_NAME], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", f"{DNS_SYNC_STEM}.timer"], check=False)
    subprocess.run(["systemctl", "--user", "restart", SERVICE_NAME], check=True)
    for _ in range(24):
        if is_port_open("127.0.0.1", PROXY_PORT):
            return True
        time.sleep(0.5)
    return is_port_open("127.0.0.1", PROXY_PORT)


def probe_targets(proxy_url: str) -> int:
    targets = [
        ("Antigravity (Google)", "https://antigravity.google"),
        ("CloudCode PA (API)", "https://daily-cloudcode-pa.googleapis.com"),
        ("OpenAI API", "https://api.openai.com/v1/models"),
        ("GitHub", "https://github.com"),
        ("HuggingFace", "https://huggingface.co"),
    ]
    ok_count = 0
    env = PROFILE.build_isolated_env()
    env["NO_PROXY"] = ""
    env["no_proxy"] = ""
    print(f"Testing outbound connectivity via {proxy_url} ...")
    for label, url in targets:
        r = subprocess.run(
            ["curl", "-sS", "-o", "/dev/null", "-w", "HTTP %{http_code} (%{time_total}s)", "--max-time", "8", "-x", proxy_url, url],
            capture_output=True,
            text=True,
            env=env,
        )
        stat_str = (r.stdout or "").strip()
        if r.returncode == 0 and stat_str and not stat_str.startswith("HTTP 000"):
            print(f"  [ OK ] {label:<22} -> {stat_str}")
            ok_count += 1
        else:
            err = (r.stderr or "").strip().splitlines()[-1] if r.stderr else f"exit {r.returncode}"
            print(f"  [WARN] {label:<22} -> {err}")
    return ok_count


def cmd_setup(args: argparse.Namespace) -> int:
    mihomo_bin = find_or_stage_mihomo_bin()
    if not mihomo_bin:
        print(
            f"Error: `mihomo` binary not found in `{PROFILE.personal_bin_dir / 'mihomo'}` or PATH.",
            file=sys.stderr,
        )
        return 1

    old_umask = os.umask(0o077)
    try:
        CONF_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        PROVIDER_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(CONF_DIR, 0o700)
        os.chmod(PROVIDER_DIR, 0o700)
    finally:
        os.umask(old_umask)

    old_secret, existing_url = read_existing_secret_and_url()
    secret = old_secret or secrets.token_hex(16)

    if args.prompt_url:
        sub_url = getpass.getpass("Paste your Clash subscription URL (hidden, not echoed): ").strip()
        if not sub_url.startswith(("http://", "https://")):
            print("Error: subscription URL must start with http:// or https://", file=sys.stderr)
            return 1
        cfg_text = build_subscription_config(
            sub_url, secret, args.region, args.tolerance, args.interval, args.cross_region_fallback
        )
    elif args.sub_url_stdin:
        sub_url = sys.stdin.readline().strip()
        if not sub_url.startswith(("http://", "https://")):
            print("Error: stdin subscription URL must start with http:// or https://", file=sys.stderr)
            return 1
        cfg_text = build_subscription_config(
            sub_url, secret, args.region, args.tolerance, args.interval, args.cross_region_fallback
        )
    elif args.sub_url:
        sub_url = args.sub_url.strip()
        if not sub_url.startswith(("http://", "https://")):
            print("Error: --sub-url must start with http:// or https://", file=sys.stderr)
            return 1
        cfg_text = build_subscription_config(
            sub_url, secret, args.region, args.tolerance, args.interval, args.cross_region_fallback
        )
    elif args.reuse_existing:
        if not existing_url:
            print("Error: No existing subscription URL found in config.yaml to reuse.", file=sys.stderr)
            return 1
        cfg_text = build_subscription_config(
            existing_url, secret, args.region, args.tolerance, args.interval, args.cross_region_fallback
        )
    elif args.import_yaml:
        src_yaml = Path(args.import_yaml).expanduser().resolve()
        if not src_yaml.is_file():
            print(f"Error: YAML file not found: {src_yaml}", file=sys.stderr)
            return 1
        dst_provider = PROVIDER_DIR / "imported_nodes.yaml"
        dst_provider.write_bytes(src_yaml.read_bytes())
        os.chmod(dst_provider, 0o600)
        cfg_text = build_local_provider_config(
            "./providers/imported_nodes.yaml",
            secret,
            args.region,
            args.tolerance,
            args.interval,
            args.cross_region_fallback,
        )
    else:
        print("Error: specify `--prompt-url`, `--sub-url-stdin`, `--sub-url`, `--import-yaml`, or `--reuse-existing`.", file=sys.stderr)
        return 1

    CONF_FILE.write_text(cfg_text, encoding="utf-8")
    os.chmod(CONF_FILE, 0o600)
    PAUSE_FLAG_FILE.unlink(missing_ok=True)

    if args.import_yaml:
        val = subprocess.run([str(mihomo_bin), "-t", "-d", str(CONF_DIR), "-f", str(CONF_FILE)], capture_output=True, text=True)
        if val.returncode != 0:
            print(f"Mihomo config validation failed:\n{val.stdout}\n{val.stderr}", file=sys.stderr)
            return 1

    if not hot_reload_or_start(mihomo_bin, old_secret):
        tail_msg = ""
        if LOG_FILE.is_file():
            tail_msg = "\n" + "\n".join(LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-15:])
        print(f"Error: Mihomo supervisor did not open 127.0.0.1:{PROXY_PORT}.{tail_msg}", file=sys.stderr)
        return 1

    time.sleep(0.8)
    # Trigger fresh subscription pull if online, then sync provider's private DNS/nameserver-policy
    try:
        controller_request(secret, "/providers/proxies/main_sub", method="PUT")
    except Exception:
        pass
    sync_provider_dns(mihomo_bin, quiet_unchanged=True)
    try:
        q_agy = urllib.parse.quote(HEALTHCHECK_URL, safe="")
        q_oa = urllib.parse.quote(OPENAI_HEALTHCHECK_URL, safe="")
        if args.cross_region_fallback:
            controller_request(secret, f"/group/{args.region.upper()}-STICKY/delay?timeout=5000&url={q_agy}")
            controller_request(secret, f"/group/{args.region.upper()}-OPENAI-STICKY/delay?timeout=5000&url={q_oa}")
        controller_request(secret, f"/group/AI-PROXY/delay?timeout=5000&url={q_agy}")
        controller_request(secret, f"/group/OPENAI-PROXY/delay?timeout=5000&url={q_oa}")
    except Exception:
        time.sleep(2.0)

    mode_tag = f"{args.region.upper()}+cross-region-fallback" if args.cross_region_fallback else f"strict-{args.region.upper()}-only"
    sup_pid = _read_alive_pid(SUPERVISOR_PID_FILE, "setup_local_mihomo.py")
    backend_desc = f"isolated-supervisor pid={sup_pid}" if DAEMON_MODE == "supervisor" else SERVICE_NAME
    print(
        f"Mihomo 24/7 daemon ({backend_desc}) is ACTIVE on http://127.0.0.1:{PROXY_PORT} "
        f"(mode={mode_tag}, tolerance={args.tolerance}ms, check_interval={args.interval}s, conf={CONF_DIR})."
    )
    inspect_active_route(secret)
    probe_targets(f"http://127.0.0.1:{PROXY_PORT}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    local_up = is_port_open("127.0.0.1", PROXY_PORT)
    tunnel_up = is_port_open("127.0.0.1", FALLBACK_TUNNEL_PORT)
    sup_pid = _read_alive_pid(SUPERVISOR_PID_FILE, "setup_local_mihomo.py")
    mh_pid = _read_alive_pid(MIHOMO_PID_FILE, "mihomo")
    backend_lbl = (
        f"isolated-supervisor(sup_pid={sup_pid}, mihomo_pid={mh_pid}, dir={CONF_DIR})"
        if DAEMON_MODE == "supervisor"
        else SERVICE_NAME
    )
    print(
        f"1. Local 24/7 AI Mihomo (127.0.0.1:{PROXY_PORT}, {backend_lbl}): "
        f"{'ONLINE (preferred, SSH-independent)' if local_up else 'NOT CONFIGURED / OFFLINE'}"
    )
    print(
        f"2. Personal SSH Reverse Tunnel (127.0.0.1:{FALLBACK_TUNNEL_PORT}): "
        f"{'ONLINE (fallback, client-dependent)' if tunnel_up else 'OFFLINE'}"
    )
    if args.no_probe:
        return 0
    if local_up:
        sec, _ = read_existing_secret_and_url()
        if sec:
            inspect_active_route(sec)
        probe_targets(f"http://127.0.0.1:{PROXY_PORT}")
    elif tunnel_up:
        probe_targets(f"http://127.0.0.1:{FALLBACK_TUNNEL_PORT}")
    return 0


def ensure_running(force: bool = False, quiet: bool = False) -> int:
    """Idempotently revive the local Mihomo supervisor if `config.yaml` exists and port is down."""
    if is_port_open("127.0.0.1", PROXY_PORT):
        if not quiet:
            print(f"[ OK ] Local Mihomo already listening on 127.0.0.1:{PROXY_PORT}.")
        return 0
    if not CONF_FILE.is_file():
        if not quiet:
            print(f"Skip: {CONF_FILE} not configured yet.", file=sys.stderr)
        return 1
    if PAUSE_FLAG_FILE.is_file() and not force:
        if not quiet:
            print(f"Skip: manual stop flag {PAUSE_FLAG_FILE} is set (pass --force or run setup to clear).")
        return 0
    if force:
        PAUSE_FLAG_FILE.unlink(missing_ok=True)
    mihomo_bin = find_or_stage_mihomo_bin()
    if not mihomo_bin:
        if not quiet:
            print("Error: `mihomo` binary not found.", file=sys.stderr)
        return 1
    ok = start_user_supervisor(mihomo_bin) if DAEMON_MODE == "supervisor" else False
    if ok:
        if not quiet:
            sup_pid = _read_alive_pid(SUPERVISOR_PID_FILE, "setup_local_mihomo.py")
            print(f"[REVIVED] Local Mihomo supervisor (pid={sup_pid}, bin={mihomo_bin.name}) restored on 127.0.0.1:{PROXY_PORT}.")
        return 0
    if not quiet:
        print(f"Error: failed to revive Mihomo on 127.0.0.1:{PROXY_PORT}.", file=sys.stderr)
    return 1


def cmd_ensure(args: argparse.Namespace) -> int:
    return ensure_running(force=bool(args.force), quiet=bool(args.quiet))


def cmd_watchdog(args: argparse.Namespace) -> int:
    """Lightweight loop (intended for isolated `tmux -L <owner>_ar`) that revives Mihomo if ever killed."""
    interval = max(5, int(args.interval))
    if not args.quiet:
        print(f"[watchdog] Monitoring 127.0.0.1:{PROXY_PORT} every {interval}s (conf={CONF_FILE})...", flush=True)
    while True:
        try:
            if CONF_FILE.is_file() and not PAUSE_FLAG_FILE.is_file() and not is_port_open("127.0.0.1", PROXY_PORT):
                ts = time.strftime("%Y-%m-%d %H:%M:%S")
                rc = ensure_running(force=False, quiet=True)
                if not args.quiet:
                    print(f"[{ts}] Port {PROXY_PORT} was closed -> ensure_running rc={rc}", flush=True)
        except Exception as exc:
            if not args.quiet:
                print(f"[watchdog] warning: {exc}", flush=True)
        time.sleep(interval)


def cmd_sync_dns(_: argparse.Namespace) -> int:
    sync_provider_dns(quiet_unchanged=False)
    return 0


def cmd_stop(_: argparse.Namespace) -> int:
    CONF_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    PAUSE_FLAG_FILE.write_text(f"{int(time.time())}\n", encoding="utf-8")
    if DAEMON_MODE == "supervisor":
        stop_supervisor_processes()
        print(f"Stopped isolated Mihomo supervisor on 127.0.0.1:{PROXY_PORT}.")
        return 0
    subprocess.run(["systemctl", "--user", "disable", "--now", f"{DNS_SYNC_STEM}.timer"], check=False)
    subprocess.run(["systemctl", "--user", "disable", "--now", SERVICE_NAME], check=False)
    print(f"Stopped `{SERVICE_NAME}`.")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Setup and manage isolated sticky single-region 24/7 local Mihomo proxy")
    sub = p.add_subparsers(dest="subcmd", required=True)

    s_up = sub.add_parser("setup", help=f"Configure and hot-reload/start 24/7 Mihomo on 127.0.0.1:{PROXY_PORT}")
    grp = s_up.add_mutually_exclusive_group(required=True)
    grp.add_argument("--prompt-url", action="store_true", help="Prompt interactively for Clash subscription URL (hidden)")
    grp.add_argument("--sub-url-stdin", action="store_true", help="Read Clash subscription URL from stdin (hides URL from /proc/pid/cmdline on shared UIDs)")
    grp.add_argument("--sub-url", help="Clash subscription HTTP(S) URL")
    grp.add_argument("--import-yaml", help="Path to an exported Clash YAML file")
    grp.add_argument("--reuse-existing", action="store_true", help="Keep existing subscription URL and update region/stickiness/DNS policy")
    s_up.add_argument("--region", choices=sorted(REGION_PATTERNS.keys()), default="jp", help="Preferred sticky exit region (default: jp)")
    s_up.add_argument("--tolerance", type=int, default=300, help="Latency hysteresis in ms before switching nodes within region (default: 300)")
    s_up.add_argument("--interval", type=int, default=1800, help="Health-check interval in seconds (default: 1800 = 30 min)")
    s_up.add_argument(
        "--cross-region-fallback",
        action="store_true",
        help="Add cross-region fallback group (off by default so non-target countries receive zero probe traffic)",
    )
    s_up.set_defaults(func=cmd_setup)

    s_st = sub.add_parser("status", help="Show active sticky exit node and test AI endpoints")
    s_st.add_argument("--no-probe", action="store_true", help="Check local listener state only without external curl probes")
    s_st.set_defaults(func=cmd_status)

    s_sd = sub.add_parser("sync-dns", help="Sync provider custom DNS / nameserver-policy into config.yaml if updated")
    s_sd.set_defaults(func=cmd_sync_dns)

    s_en = sub.add_parser("ensure", help="Idempotently start local Mihomo if config.yaml exists and port is down")
    s_en.add_argument("--force", action="store_true", help="Clear manual stop flag if set")
    s_en.add_argument("--quiet", action="store_true", help="Suppress stdout when already running")
    s_en.set_defaults(func=cmd_ensure)

    s_wd = sub.add_parser("watchdog", help="Run periodic health check to auto-revive local Mihomo if killed")
    s_wd.add_argument("--interval", type=int, default=600, help="Check interval in seconds (default: 600 = 10 min)")
    s_wd.add_argument("--quiet", action="store_true", help="Quiet mode")
    s_wd.set_defaults(func=cmd_watchdog)

    s_sp = sub.add_parser("stop", help="Stop 24/7 local Mihomo daemon")
    s_sp.set_defaults(func=cmd_stop)

    s_sv = sub.add_parser("_supervise", help=argparse.SUPPRESS)
    s_sv.add_argument("--mihomo-bin", required=True)
    s_sv.set_defaults(func=cmd_supervise)

    args = p.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
