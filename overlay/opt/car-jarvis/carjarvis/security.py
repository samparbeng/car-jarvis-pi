"""Browser boundary for the LAN dashboard; this is not a replacement for authentication."""
import ipaddress
import json
import socket
import subprocess
import threading
import time
import urllib.parse
from .common import setting

HEADERS = {
    'X-Content-Type-Options': 'nosniff',
    'X-Frame-Options': 'DENY',
    'Referrer-Policy': 'no-referrer',
    'Content-Security-Policy': "frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'",
    'Permissions-Policy': 'camera=(), microphone=(), geolocation=(self)',
}
_lock = threading.Lock()
_hosts = (0, set())

def allowed_hosts():
    global _hosts
    with _lock:
        if time.monotonic() - _hosts[0] < 15:
            return set(_hosts[1])
        name = socket.gethostname().lower().rstrip('.')
        hosts = {'localhost', '127.0.0.1', '::1', name, name + '.local'}
        hosts.update(h.strip().lower().rstrip('.') for h in setting('WEB_ALLOWED_HOSTS').split(',') if h.strip())
        try:
            result = subprocess.run(['ip', '-j', 'address', 'show'], capture_output=True, text=True, timeout=2, check=True)
            for interface in json.loads(result.stdout):
                for addr in interface.get('addr_info', []):
                    value = addr.get('local')
                    if value:
                        hosts.add(str(ipaddress.ip_address(value)))
        except (OSError, subprocess.SubprocessError, ValueError):
            try:
                hosts.update(a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None))
            except OSError:
                pass
        _hosts = (time.monotonic(), hosts)
        return set(hosts)

def authority(value, scheme='http'):
    if not value or any(c.isspace() for c in value) or any(c in value for c in '/\\@#?,'):
        raise ValueError('Invalid Host')
    parsed = urllib.parse.urlsplit(scheme + '://' + value)
    host, port = parsed.hostname, parsed.port
    if not host or parsed.username or parsed.password:
        raise ValueError('Invalid Host')
    return host.lower().rstrip('.'), port or (443 if scheme == 'https' else 80)

def request_allowed(req):
    """Reject hostile Host/DNS rebinding and cross-origin browser API requests.

Non-browser clients may omit Origin but must use an allowed host and JSON for
POST bodies. Proxy Host overrides are deliberately not trusted.
"""
    hosts = req.headers.get_all('Host', [])
    if len(hosts) != 1:
        req.send(400, {'error': 'One Host header is required'})
        return False
    try:
        target = authority(hosts[0])
    except ValueError:
        req.send(400, {'error': 'Invalid Host header'})
        return False
    if target[0] not in allowed_hosts():
        req.send(421, {'error': 'Use this Pi\'s hostname or IP address'})
        return False
    api = req.path.split('?', 1)[0].startswith('/api/')
    site = req.headers.get('Sec-Fetch-Site', '').lower()
    if site == 'cross-site' and (api or req.command != 'GET'):
        req.send(403, {'error': 'Cross-site requests are not allowed'})
        return False
    if req.command != 'POST':
        return True
    origin = req.headers.get('Origin')
    referer = req.headers.get('Referer') if not origin else None
    if origin or referer:
        try:
            source = urllib.parse.urlsplit(origin or referer)
            if source.scheme != 'http' or not source.netloc or source.username or source.password or authority(source.netloc, source.scheme) != target:
                raise ValueError('Origin mismatch')
            if origin and (source.path not in ('', '/') or source.query or source.fragment):
                raise ValueError('Malformed Origin')
        except ValueError:
            req.send(403, {'error': 'Only same-origin browser requests are allowed'})
            return False
    return True
