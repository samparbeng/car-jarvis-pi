# Security model

Car Jarvis is a local car/home-network appliance. This installation intentionally keeps password-free dashboard access at the owner's request. Anyone who can reach the Pi can therefore use its dashboard APIs. Browser origin and Host checks reduce cross-site and DNS-rebinding attacks; they do not authenticate LAN clients. HTTP traffic is not encrypted. Do not publish the dashboard or management ports to the internet.

## Application protections

- The public dashboard rejects unexpected Host names, cross-site API requests and cross-origin browser actions. Additional explicit hosts can be configured with `WEB_ALLOWED_HOSTS`; wildcard hosts and forwarded Host headers are not trusted.
- Dashboard JSON requests are object-only and limited to 64 KiB. Duplicate keys, non-finite numbers, invalid framing and simple HTML-form content types are rejected. Concurrent connections and read time are bounded.
- Security headers prevent framing, disable MIME sniffing, suppress referrers and restrict embedding/form destinations. Existing inline dashboard scripts remain supported; this is not a strict script CSP.
- Backend services bind to loopback. Jellyfin streaming uses authorization headers rather than API-key URL parameters. Player queue files and sensitive service state require owner-only access.
- `WEB_PASSWORD` enables optional Basic authentication. Use a trusted network or a separately designed HTTPS endpoint; Basic authentication over plain HTTP is not encryption.
- Pi code updates have rollback snapshots and health checks. Changes do not silently enable remote access, wipe runtime state or guess manufacturer-specific vehicle signals.

## Operational checks

Keep Wi-Fi/hotspot and SSH/Jellyfin/VNC credentials private. Review remote access and firewall rules separately. The application release does not claim to replace an OS firewall, TLS termination, security updates or a full third-party dependency audit. SSH and VNC remain available because this appliance is headless. Existing RPC/NFS configuration is not changed automatically.

CI checks the HTTP boundary and key regression cases with a read-only token and a commit-pinned checkout action. Dependabot proposes Python and GitHub Actions updates weekly after this configuration is published; updates still require review and hardware checks.

Report potential vulnerabilities privately to the repository owner or through a private GitHub security advisory. Do not put credentials, audio recordings, location history or a live exploit containing private data in a public issue.
