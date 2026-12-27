"""Route aiohttp sessions through the configured proxy setting."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from yarl import URL


if TYPE_CHECKING:
    from src.utils.socks import SocksConnector


SOCKS_SCHEMES = ("socks5", "socks5h")


def socks_proxy(proxy: str | None) -> str | None:
    """Return the setting when it names a usable SOCKS5 proxy, which aiohttp needs as a connector.

    A SOCKS URL without a host or a valid port stays a per-request proxy, so aiohttp
    rejects it there like any other unusable proxy URL.
    """
    try:
        url = URL(proxy or "")
        port = url.port
        usable = url.scheme in SOCKS_SCHEMES and bool(url.host) and port is not None and 0 < port < 65536
    except ValueError:
        return None
    return proxy if usable else None


def request_proxy(proxy: str | None) -> str | None:
    """Return the per-request `proxy=` value: everything but a usable SOCKS5 setting."""
    return None if not proxy or socks_proxy(proxy) else proxy


def proxy_connector(proxy: str | None, **kwargs: Any) -> SocksConnector | None:
    """Return a SOCKS5 connector for a usable SOCKS setting; None keeps aiohttp's default connector."""
    if (socks := socks_proxy(proxy)) is None:
        return None

    from aiohttp_socks import ProxyType

    from src.utils.socks import SocksConnector

    url = URL(socks)
    assert url.host is not None and url.port is not None
    # socks5 and socks5h both resolve hostnames at the proxy, as Chromium does for SOCKS5.
    return SocksConnector(
        url.host, url.port, ProxyType.SOCKS5,
        username=url.user, password=url.password, rdns=True, **kwargs,
    )
