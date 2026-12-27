"""The SOCKS5 connector. Imported only when a SOCKS proxy is set, because aiohttp-socks is large."""

from __future__ import annotations

import ssl
from typing import Any

import aiohttp
from aiohttp_socks import ProxyConnectionError, ProxyConnector, ProxyError, ProxyTimeoutError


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
