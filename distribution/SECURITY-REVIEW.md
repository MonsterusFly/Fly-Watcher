# Public beta security review — OPEN
Candidate source 816c363318adc3cc455c2372c1dd4584a7439dd4. The digest must be recorded from the actual registry and audit evidence. No approval yet.
- Confirm high/critical scan findings resolved; review medium/low and unknown coverage, runtime extensions and base OS. Scan results are not a penetration test.
- Chromium --no-sandbox, host networking, shared UID and X11: trusted administrators/controllers only; no tenant isolation. Browser can reach private network services. Restrict access with VPN/firewall. HTTPS protects credentials in transit but does not replace trust restrictions.
- Nonempty 1–128 character password policy permits weak passwords. Strong unique passwords required operationally for remote access. No public plaintext HTTP. Verify rate limits and session invalidation.
- Archives include browser cookies and secrets, not encrypted. Only import trusted archives. Restore crash consistency and disk exhaustion need review; retain offline backups. 
- TURN uses shared-secret credentials and private-peer ACL with a local server exception; review abuse potential and firewall rules. Verify actual relay candidate, not only remote playback.
- Lock is advisory; older images do not honor it. Never share appdata across versions.
- Review authentication on every administrative route, WebSocket permissions, upload sizes, browser extension update provenance and CSRF/origin checks. 
- Record reviewer, date, digest, findings and fixes. Any rebuild needs fresh audit and regression tests. No stable promotion until signed off.
