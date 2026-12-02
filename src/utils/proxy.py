"""Route aiohttp sessions through the configured proxy setting."""

from __future__ import annotations

import ssl
from typing import Any

import aiohttp
from aiohttp_socks import (
    ProxyConnectionError,
    ProxyConnector,
    ProxyError,
    ProxyTimeoutError,
    ProxyType,
)
from yarl import URL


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


class SocksConnector(ProxyConnector):
    """Raise aiohttp's connection errors, which TDM's retry loops handle, for SOCKS failures.

    aiohttp-socks raises its own exception types, which subclass only Exception.
    """

    async def _wrap_create_connection(self, *args: Any, req: aiohttp.ClientRequest,
                                      client_error: type[Exception] = aiohttp.ClientConnectorError,
                                      **kwargs: Any) -> Any:
        try:
            return await super()._wrap_create_connection(*args, req=req, client_error=client_error, **kwargs)
        except ProxyTimeoutError as error:
            raise aiohttp.ConnectionTimeoutError(f"SOCKS proxy timed out connecting to {req.host}") from error
        except (ProxyConnectionError, ProxyError) as error:
            raise client_error(req.connection_key, OSError(str(error))) from error
        # The TLS handshake runs inside aiohttp-socks; map its errors as TCPConnector does.
        except ssl.CertificateError as error:
            raise aiohttp.ClientConnectorCertificateError(req.connection_key, error) from error
        except ssl.SSLError as error:
            raise aiohttp.ClientConnectorSSLError(req.connection_key, error) from error
        except OSError as error:
            if error.errno is None and isinstance(error, TimeoutError):
                raise
            raise client_error(req.connection_key, error) from error


def proxy_connector(proxy: str | None, **kwargs: Any) -> SocksConnector | None:
    """Return a SOCKS5 connector for a usable SOCKS setting; None keeps aiohttp's default connector."""
    if (socks := socks_proxy(proxy)) is None:
        return None
    url = URL(socks)
    assert url.host is not None and url.port is not None
    # socks5 and socks5h both resolve hostnames at the proxy, as Chromium does for SOCKS5.
    return SocksConnector(
        url.host, url.port, ProxyType.SOCKS5,
        username=url.user, password=url.password, rdns=True, **kwargs,
    )
