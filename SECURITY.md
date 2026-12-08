# Security & Academic Ethics Policy

## Authorized Lab Scope

Air2Shell is built strictly for **isolated, authorized university lab environments** and computer-networking education:

1. **Owned & Isolated Hardware Only:** Live wireless, DNS, and Layer-2 modules must only be executed against dedicated lab routers, test devices, and private subnets (e.g. `192.168.4.0/24`) owned by the instructor or lab team.
2. **No Brand Cloning or Credential Harvesting:** The built-in awareness portal (`lab/core/site_cloner.py`) generates neutral educational notices only (`portal.lab`) and intentionally disables external website scraping and credential-form cloning.
3. **Control-Plane Separation:** The Air2Shell broker binds its operator API and PTY terminal strictly to `127.0.0.1` and enforces `X-Air2Shell-Token` authentication for any non-loopback control requests. Never expose the control plane directly to untrusted or student-accessible networks; use `--portal-port` for the isolated, read-only awareness portal.
4. **Offense Paired with Defense:** Every practical demonstration must include the corresponding detection and mitigation verification (WPA3/PMF, DoH/DoT + DNSSEC + HTTPS, Static ARP / DAI / `arpwatch`).

## Reporting a Vulnerability

If you discover a security issue in Air2Shell's control plane, scripts, or web dashboard, please open a private security advisory on GitHub or contact the repository maintainers before disclosing details publicly.
