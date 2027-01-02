"""HTTP/API data source client with SSRF protection.

Used by `domain.data_sync` (fetch a remote file) and `domain.connection_probes` (test a connection). Every request
resolves the host once, rejects internal addresses unless the host or network is explicitly allowed in settings
(`http_source_allowed_hostnames` / `http_source_allowed_networks`), then connects to the pinned IP while sending the
original Host header and TLS SNI. Redirects, environment proxies and oversized bodies are refused.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse, urlunsplit

import httpx

from app.core.dependency_log import EXTERNAL_SOURCE, report_failure, report_status
from app.core.errors import AppError
from app.integrations.s3_storage import RemoteObject


class HTTPRemoteSourceClient:
    def get_object(
        self,
        *,
        url: str,
        headers: dict[str, str] | None = None,
        timeout_seconds: int = 30,
        verify_tls: bool = True,
        max_bytes: int | None = None,
        allowed_hosts: frozenset[str] = frozenset(),
        allowed_networks: tuple = (),
    ) -> RemoteObject:
        pinned_url, host_header, sni_hostname = _pinned_http_target(url, allowed_hosts=allowed_hosts, allowed_networks=allowed_networks)
        request_headers = {**(headers or {}), "host": host_header}
        try:
            # trust_env=False: an environment proxy would resolve the name itself and bypass the pinned address.
            # follow_redirects=False: a redirect target has not been checked.
            with httpx.Client(verify=verify_tls, timeout=timeout_seconds, follow_redirects=False, trust_env=False) as client:
                with client.stream("GET", pinned_url, headers=request_headers, extensions={"sni_hostname": sni_hostname}) as response:
                    report_status(EXTERNAL_SOURCE, "get", response.status_code)
                    if 300 <= response.status_code < 400:
                        raise AppError("http_redirect_not_allowed", "HTTP/API source redirects are not allowed", status_code=422)
                    if response.status_code == 404:
                        raise AppError("remote_file_not_found", "HTTP/API source was not found", status_code=404)
                    if response.status_code in {401, 403}:
                        raise AppError("authentication_failed", "HTTP/API source authentication failed", status_code=503)
                    if response.status_code >= 400:
                        raise AppError("connection_failed", "HTTP/API source fetch failed", status_code=503, details={"status_code": response.status_code})
                    length_header = response.headers.get("content-length")
                    content_length = int(length_header) if length_header and length_header.isdigit() else None
                    if max_bytes is not None and content_length is not None and content_length > max_bytes:
                        raise AppError("sync_file_too_large", "HTTP/API source exceeds the configured size limit", status_code=413)
                    # Content-Length can be absent or wrong, so the limit is also enforced while streaming.
                    body = bytearray()
                    chunk_size = min(65536, max_bytes + 1) if max_bytes is not None else 65536
                    for chunk in response.iter_bytes(chunk_size=max(1, chunk_size)):
                        if max_bytes is not None and len(body) + len(chunk) > max_bytes:
                            raise AppError("sync_file_too_large", "HTTP/API source exceeds the configured size limit", status_code=413)
                        body.extend(chunk)
                    return RemoteObject(body=bytes(body), etag=response.headers.get("etag"), content_type=response.headers.get("content-type"), content_length=content_length if content_length is not None else len(body))
        except httpx.TimeoutException as exc:
            report_failure(EXTERNAL_SOURCE, "get", exc)
            raise AppError("connection_timeout", "HTTP/API source timed out", status_code=503) from exc
        except httpx.HTTPError as exc:
            report_failure(EXTERNAL_SOURCE, "get", exc)
            raise AppError("connection_failed", "HTTP/API source fetch failed", status_code=503) from exc

    def probe(
        self,
        *,
        url: str,
        headers: dict[str, str] | None = None,
        timeout_seconds: int = 30,
        verify_tls: bool = True,
        allowed_hosts: frozenset[str] = frozenset(),
        allowed_networks: tuple = (),
    ) -> int:
        pinned_url, host_header, sni_hostname = _pinned_http_target(url, allowed_hosts=allowed_hosts, allowed_networks=allowed_networks)
        request_headers = {**(headers or {}), "host": host_header}
        try:
            with httpx.Client(verify=verify_tls, timeout=timeout_seconds, follow_redirects=False, trust_env=False) as client:
                response = client.head(pinned_url, headers=request_headers, extensions={"sni_hostname": sni_hostname})
                # Servers without HEAD support: fall back to a one-byte ranged GET instead of downloading the body.
                if response.status_code in {405, 501}:
                    request_headers["range"] = "bytes=0-0"
                    with client.stream("GET", pinned_url, headers=request_headers, extensions={"sni_hostname": sni_hostname}) as streamed:
                        response = streamed
                        next(streamed.iter_bytes(), b"")
                        status_code = streamed.status_code
                else:
                    status_code = response.status_code
        except httpx.TimeoutException as exc:
            report_failure(EXTERNAL_SOURCE, "connection_test", exc)
            raise AppError("connection_timeout", "HTTP/API source timed out", status_code=503) from exc
        except httpx.HTTPError as exc:
            report_failure(EXTERNAL_SOURCE, "connection_test", exc)
            raise AppError("connection_failed", "HTTP/API source connection failed", status_code=503) from exc
        report_status(EXTERNAL_SOURCE, "connection_test", status_code)
        _validate_http_status(status_code)
        return status_code


def _pinned_http_target(url: str, *, allowed_hosts: frozenset[str] = frozenset(), allowed_networks: tuple = ()) -> tuple[str, str, str]:
    """Validate `url` and return (URL with the resolved IP, Host header, SNI hostname).

    Connecting to the IP that was checked prevents DNS rebinding between the check and the connection.
    The host is refused if any resolved address is internal, not only the pinned first one, so DNS answers that
    mix public and internal addresses are refused too.
    """
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise AppError("http_source_url_invalid", "HTTP/API source URL is invalid", status_code=422)
    hostname = parsed.hostname.lower().rstrip(".")
    addresses = _resolved_addresses(hostname)
    host_allowed = hostname in allowed_hosts
    if any(_address_is_blocked(address) and not host_allowed and not any(address in network for network in allowed_networks) for address in addresses):
        raise AppError("http_source_ssrf_blocked", "HTTP/API source target is not allowed", status_code=422)
    address = addresses[0]
    pinned_host = f"[{address.compressed}]" if address.version == 6 else address.compressed
    if parsed.port:
        pinned_host = f"{pinned_host}:{parsed.port}"
    pinned_url = urlunsplit((parsed.scheme, pinned_host, parsed.path or "/", parsed.query, ""))
    host_header = hostname
    default_port = 443 if parsed.scheme == "https" else 80
    if parsed.port and parsed.port != default_port:
        host_header = f"{host_header}:{parsed.port}"
    return pinned_url, host_header, hostname


def _resolved_addresses(hostname: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        addresses = [ipaddress.ip_address(hostname)]
    except ValueError:
        try:
            addresses = [ipaddress.ip_address(result[4][0]) for result in socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)]
        except OSError as exc:
            report_failure(EXTERNAL_SOURCE, "name_lookup", exc)
            raise AppError("http_source_dns_failed", "HTTP/API source host could not be resolved", status_code=422) from exc
    return list(dict.fromkeys(addresses))


# CHG-520 SSRF520-001: shared address space (RFC 6598) is not "private" to Python, but it holds internal endpoints
# such as some cloud metadata services (100.100.100.200).
_SHARED_ADDRESS_SPACE = ipaddress.ip_network("100.64.0.0/10")


def _address_is_blocked(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return (address.is_loopback or address.is_link_local or address.is_private or address.is_multicast or address.is_reserved
            or address.is_unspecified or (address.version == 4 and address in _SHARED_ADDRESS_SPACE))


def _validate_http_status(status_code: int) -> None:
    if 300 <= status_code < 400:
        raise AppError("http_redirect_not_allowed", "HTTP/API source redirects are not allowed", status_code=422)
    if status_code == 404:
        raise AppError("remote_file_not_found", "HTTP/API source was not found", status_code=404)
    if status_code in {401, 403}:
        raise AppError("authentication_failed", "HTTP/API source authentication failed", status_code=503)
    if status_code >= 400:
        raise AppError("connection_failed", "HTTP/API source connection failed", status_code=503, details={"status_code": status_code})
