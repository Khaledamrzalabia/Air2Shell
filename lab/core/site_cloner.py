#!/usr/bin/env python3
"""
site_cloner.py - Safe Academic Awareness Portal Generator for Air2Shell.
Generates neutral, locally hosted network-security awareness pages for lab
demonstrations (no external brand cloning or credential harvesting), aligned
with the academic charter in CLAUDE.md.
"""

import os
import sys
import re
import html
import time
import urllib.parse
from typing import Dict, Any, Optional

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LAB_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, ".."))
OUTPUT_DIR = os.path.join(LAB_ROOT, "outputs", "dns")

_SAFE_DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")

AWARENESS_TEMPLATES: Dict[str, Dict[str, str]] = {
    "awareness_default": {
        "title": "Lab Security Awareness Portal",
        "heading": "Untrusted Network & DNS Redirection Awareness",
        "body": (
            "You reached this local educational notice because the isolated lab DNS "
            "resolver redirected this test domain. On a real untrusted public Wi-Fi "
            "network, unencrypted HTTP and plain DNS can be intercepted or redirected."
        ),
        "tips": [
            "Always verify HTTPS and never bypass browser TLS certificate warnings.",
            "Enable Encrypted DNS (DoH / DoT) in your operating system and browser.",
            "Disable automatic joining for open Wi-Fi networks.",
            "Use a trusted VPN when connecting to public or shared networks.",
        ],
    },
    "https_defense": {
        "title": "HTTPS & Certificate Verification Lab",
        "heading": "Why HTTPS + HSTS + DNSSEC Protect You",
        "body": (
            "This isolated lab page demonstrates what happens over plain HTTP when DNS "
            "is redirected locally. Modern HTTPS with HSTS and DNSSEC prevents silent "
            "redirection and alerts users immediately when a certificate does not match."
        ),
        "tips": [
            "Check for valid TLS certificates issued to the exact domain name.",
            "Compare plain dig queries against encrypted DoH/DoT lookups.",
            "Enable DNSSEC validation on recursive resolvers.",
        ],
    },
}


def _render_awareness_html(domain: str, template_key: str = "awareness_default") -> str:
    tpl = AWARENESS_TEMPLATES.get(template_key, AWARENESS_TEMPLATES["awareness_default"])
    safe_domain = html.escape(domain, quote=True)
    safe_title = html.escape(tpl["title"])
    safe_heading = html.escape(tpl["heading"])
    safe_body = html.escape(tpl["body"])
    tips_html = "\n".join(f"      <li>{html.escape(t)}</li>" for t in tpl["tips"])
    ts_now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    return f"""<!DOCTYPE html>
<html lang="en" dir="ltr">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{safe_title}</title>
  <style>
    body {{
      margin: 0; min-height: 100vh; display: flex; align-items: center;
      justify-content: center; background: #0b0f17; color: #e2e8f0;
      font-family: system-ui, -apple-system, "Segoe UI", sans-serif; padding: 24px;
    }}
    .card {{
      max-width: 600px; background: #131a26; border: 1px solid #263248;
      border-radius: 12px; padding: 32px; box-shadow: 0 12px 32px rgba(0,0,0,0.45);
    }}
    .tag {{
      display: inline-block; font-size: 11px; letter-spacing: 1px; font-weight: 700;
      color: #38bdf8; border: 1px solid #1e3a5f; background: rgba(56,189,248,0.08);
      border-radius: 6px; padding: 4px 10px; margin-bottom: 14px;
    }}
    h1 {{ font-size: 20px; margin: 0 0 12px; color: #f87171; }}
    p {{ line-height: 1.65; color: #cbd5e1; font-size: 14.5px; }}
    .meta {{
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px;
      color: #94a3b8; background: #0f1520; border: 1px solid #1e293b;
      border-radius: 6px; padding: 10px 12px; margin: 16px 0;
    }}
    ul {{ line-height: 1.8; color: #cbd5e1; font-size: 14px; padding-left: 20px; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="tag">AIR2SHELL // ISOLATED ACADEMIC LAB</div>
    <h1>{safe_heading}</h1>
    <p>{safe_body}</p>
    <div class="meta">
      Test Domain: <strong>{safe_domain}</strong><br>
      Mode: Neutral Awareness Notice (No Credentials Collected)<br>
      Generated: {ts_now}
    </div>
    <p><strong>Defensive Countermeasures:</strong></p>
    <ul>
{tips_html}
    </ul>
  </div>
</body>
</html>
"""


def _read_lab_dns_ip(lab_root: str) -> str:
    dns_local_ip = "192.168.4.1"
    cfg_file = os.path.join(lab_root, "config.env")
    if os.path.isfile(cfg_file):
        try:
            with open(cfg_file, "r", encoding="utf-8") as cf:
                for line in cf:
                    if line.startswith("DNS_LOCAL_IP="):
                        val = line.split("=", 1)[1].strip().strip('"').strip("'")
                        if val:
                            dns_local_ip = val
        except Exception:
            pass
    return dns_local_ip


def clone_target_url(
    url: str,
    target_domain: Optional[str] = None,
    lab_root: str = LAB_ROOT,
    timeout: float = 8.0,
    template: str = "awareness_default",
) -> Dict[str, Any]:
    """
    Stages a neutral, locally generated awareness portal for the given lab test
    domain (e.g. portal.lab) and writes the corresponding dnsmasq hosts file.

    External web scraping and credential-form cloning are intentionally disabled
    to uphold academic safety and prevent SSRF / brand-impersonation risks.
    """
    raw = (url or "").strip()
    if raw.startswith(("http://", "https://")):
        parsed = urllib.parse.urlparse(raw)
        candidate = (target_domain or parsed.hostname or "").lower().strip()
    else:
        candidate = (target_domain or raw.split("/")[0].split(":")[0]).lower().strip()

    domain = candidate or "portal.lab"
    if not _SAFE_DOMAIN_RE.match(domain) or len(domain) > 253:
        return {"ok": False, "error": f"Invalid lab test domain: {domain!r}"}

    out_dir = os.path.join(lab_root, "outputs", "dns")
    os.makedirs(out_dir, exist_ok=True)
    out_file = os.path.join(out_dir, "cloned_portal.html")

    page_html = _render_awareness_html(domain, template_key=template)
    with open(out_file, "w", encoding="utf-8") as f:
        f.write(page_html)

    dns_local_ip = _read_lab_dns_ip(lab_root)
    hosts_file = os.path.join(out_dir, "cloned_hosts.conf")
    with open(hosts_file, "w", encoding="utf-8") as hf:
        hf.write("# Air2Shell Isolated Lab Awareness DNS Mapping\n")
        hf.write(f"{dns_local_ip} {domain}\n")
        if not domain.startswith("www."):
            hf.write(f"{dns_local_ip} www.{domain}\n")

    ts_now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    tpl = AWARENESS_TEMPLATES.get(template, AWARENESS_TEMPLATES["awareness_default"])
    return {
        "ok": True,
        "url": f"http://{domain}",
        "domain": domain,
        "title": tpl["title"],
        "file_path": out_file,
        "hosts_file": hosts_file,
        "forms_rewritten": 0,
        "flow_type": "AWARENESS_ONLY (Neutral Educational Notice)",
        "has_password_field": False,
        "bytes_saved": len(page_html.encode("utf-8")),
        "target_ip": dns_local_ip,
        "timestamp": ts_now,
    }


def main():
    target_dom = sys.argv[1] if len(sys.argv) > 1 else "portal.lab"
    tpl = sys.argv[2] if len(sys.argv) > 2 else "awareness_default"
    result = clone_target_url(target_dom, target_domain=target_dom, template=tpl)
    if result.get("ok"):
        print(f"[+] Staged neutral awareness portal for '{result['domain']}' -> {result['target_ip']}")
        print(f"[+] File: {result['file_path']} ({result['bytes_saved']} bytes)")
    else:
        print(f"[-] ERROR: {result.get('error')}")
        sys.exit(1)


if __name__ == "__main__":
    main()
