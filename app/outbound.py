"""HTTPS for model calls. Resolve once and connect to the vetted IP with the original TLS name."""
from ipaddress import ip_address
import re
import socket
from urllib.parse import urlsplit

import httpx
from cryptography.fernet import InvalidToken


def mask(cipher, encrypted):
    if not encrypted:
        return None
    try:
        value = cipher.decrypt(encrypted.encode()).decode()
    except (InvalidToken, UnicodeError):
        return "••••"
    return "••••" + (value[-4:] if len(value) > 4 else "")


def public(address):
    ip = ip_address(address)
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return (ip.is_global and not ip.is_multicast and not ip.is_reserved
            and not ip.is_loopback and not ip.is_link_local and not ip.is_unspecified
            and not getattr(ip, "sixtofour", None) and not getattr(ip, "teredo", None))


def permitted_url(url):
    try:
        if not re.fullmatch(r"https://[A-Za-z0-9._:\[\]-]+(?:/[A-Za-z0-9._~/-]*)?", url):
            return False
        u = urlsplit(url)
        host = (u.hostname or "").rstrip(".")
        if not host or u.port == 0 or ".." in u.path.split("/") or host.endswith((".localhost", ".local", ".internal")):
            return False
        try:
            return public(str(ip_address(host)))
        except ValueError:
            return "." in host and host.split(".")[-1].isalpha() and httpx.URL(url).host == host
    except (ValueError, httpx.InvalidURL):
        return False


def public_address(host, port):
    try:
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise ValueError("Недоступен адрес модели") from None
    addresses = [r[4][0] for r in records]
    if not addresses or not all(public(a) for a in addresses):
        raise ValueError("Требуется публичный адрес модели")
    return addresses[0]


def post_model(url, *, headers, json, timeout, follow_redirects=False):
    if follow_redirects or not permitted_url(url):
        raise ValueError("Адрес модели не разрешён")
    target = httpx.URL(url)
    ip = public_address(target.host, target.port or 443)
    with httpx.Client(trust_env=False, timeout=timeout, follow_redirects=False) as client:
        return client.post(target.copy_with(host=ip), json=json,
                           headers={**headers, "Host": target.netloc.decode("ascii")},
                           extensions={"sni_hostname": target.host})
