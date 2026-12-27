"""
Controles de seguridad para contenido RSS/Atom no confiable:
- Prevención de SSRF (esquemas permitidos, bloqueo de IP privadas/loopback/link-local/metadatos).
- Protección frente a DNS rebinding mediante validación de IPs resueltas antes de conectar.
- Límite de tamaño comprimido y descomprimido (protección contra zip/gzip bombs).
- Protección contra XXE y XML bombs (rechazo de DOCTYPE / ENTITY).
- Sanitización de URLs de artículos (bloqueo de javascript:, data:, vbscript:).
- Protección contra path traversal en escrituras locales.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import zlib
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import requests

ALLOWED_SCHEMES = {"http", "https"}
BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata",
    "instance-data",
}

DEFAULT_MAX_COMPRESSED_BYTES = 5 * 1024 * 1024  # 5 MB
DEFAULT_MAX_DECOMPRESSED_BYTES = 10 * 1024 * 1024  # 10 MB

# Patrones XML peligrosos (XXE / Billion Laughs)
_UNSAFE_XML_PATTERN = re.compile(
    rb"<!\s*(DOCTYPE|ENTITY)\b",
    re.IGNORECASE,
)


class UnsafeUrlError(ValueError):
    """La URL viola las reglas de seguridad (esquema, host o IP interna/SSRF)."""


class ResponseTooLargeError(ValueError):
    """La respuesta excede el límite seguro de bytes comprimidos o descomprimidos."""


class UnsafeXmlError(ValueError):
    """El documento XML contiene declaraciones peligrosas (DOCTYPE/ENTITY/XXE)."""


def is_public_ip(ip_str: str) -> bool:
    """Devuelve True solo si la IP es globalmente enrutable (ni privada, loopback, link-local ni reservada)."""
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False

    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped

    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    ):
        return False
    # Bloquear explícitamente rango CGNAT 100.64.0.0/10 y metadatos cloud 169.254.169.254
    if isinstance(addr, ipaddress.IPv4Address):
        if addr in ipaddress.ip_network("100.64.0.0/10"):
            return False
        if str(addr) == "169.254.169.254":
            return False
    return bool(addr.is_global)


def validate_url_target(
    url: str,
    *,
    allow_private_ips: bool = False,
    resolver: Callable[[str], list[str]] | None = None,
) -> tuple[str, list[str]]:
    """
    Valida una URL de origen o destino de redirección contra SSRF.
    Devuelve (url_limpia, lista_de_ips_validadas).
    """
    cleaned = (url or "").strip()
    if not cleaned or any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise UnsafeUrlError("URL vacía o con caracteres de control")

    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        raise UnsafeUrlError(f"Esquema no permitido: {scheme!r}")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise UnsafeUrlError("URL sin nombre de host")

    if not allow_private_ips:
        if hostname in BLOCKED_HOSTNAMES or hostname.endswith((".local", ".internal", ".localhost")):
            raise UnsafeUrlError(f"Host interno bloqueado: {hostname}")

        # Si el host es una IP literal, validarla directamente
        try:
            ipaddress.ip_address(hostname)
            if not is_public_ip(hostname):
                raise UnsafeUrlError(f"Dirección IP no pública bloqueada: {hostname}")
            return cleaned, [hostname]
        except ValueError:
            pass

        # Resolver DNS y verificar que TODAS las IPs sean públicas (mitigación DNS rebinding)
        if resolver is not None:
            ips = resolver(hostname)
        else:
            try:
                infos = socket.getaddrinfo(hostname, parsed.port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM)
                ips = sorted({str(info[4][0]) for info in infos})
            except socket.gaierror as exc:
                raise UnsafeUrlError(f"No se pudo resolver DNS para {hostname}: {exc}") from exc

        if not ips:
            raise UnsafeUrlError(f"Sin direcciones DNS para {hostname}")
        for ip in ips:
            if not is_public_ip(ip):
                raise UnsafeUrlError(f"Host {hostname} resuelve a IP interna bloqueada: {ip}")
        return cleaned, ips

    return cleaned, []


def read_bounded_response(
    resp: requests.Response,
    *,
    max_compressed_bytes: int = DEFAULT_MAX_COMPRESSED_BYTES,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> tuple[bytes, int]:
    """
    Lee el cuerpo de una respuesta HTTP en streaming acotando tanto el tamaño en cable
    (comprimido) como el tamaño descomprimido para impedir bombas de descompresión.
    Devuelve (contenido_descomprimido, bytes_comprimidos_descargados).
    """
    content_length = resp.headers.get("Content-Length")
    if content_length:
        try:
            cl_val = int(content_length)
            if cl_val > max_compressed_bytes:
                raise ResponseTooLargeError(
                    f"Content-Length ({cl_val} B) excede el límite ({max_compressed_bytes} B)"
                )
        except ValueError:
            pass

    encoding = (resp.headers.get("Content-Encoding") or "").strip().lower()
    raw_chunks = bytearray()

    # Leer bytes crudos del stream sin descompresión automática descontrolada cuando es posible
    raw_stream = getattr(resp, "raw", None)
    if raw_stream is not None and hasattr(raw_stream, "read") and encoding in ("gzip", "deflate", ""):
        while True:
            try:
                chunk = raw_stream.read(16384, decode_content=False)
            except TypeError:
                chunk = raw_stream.read(16384)
            if not chunk:
                break
            raw_chunks.extend(chunk)
            if len(raw_chunks) > max_compressed_bytes:
                raise ResponseTooLargeError(
                    f"Cuerpo comprimido excede {max_compressed_bytes} B"
                )
        wire_bytes = len(raw_chunks)

        if encoding == "gzip":
            decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
            try:
                out = decompressor.decompress(bytes(raw_chunks), max_decompressed_bytes + 1)
            except zlib.error as exc:
                raise ResponseTooLargeError(f"Error al descomprimir gzip: {exc}") from exc
            if len(out) > max_decompressed_bytes or decompressor.unconsumed_tail:
                raise ResponseTooLargeError(
                    f"Cuerpo descomprimido excede {max_decompressed_bytes} B (posible gzip bomb)"
                )
            return out, wire_bytes

        if encoding == "deflate":
            decompressor = zlib.decompressobj(zlib.MAX_WBITS)
            try:
                out = decompressor.decompress(bytes(raw_chunks), max_decompressed_bytes + 1)
            except zlib.error:
                decompressor = zlib.decompressobj(-zlib.MAX_WBITS)
                try:
                    out = decompressor.decompress(bytes(raw_chunks), max_decompressed_bytes + 1)
                except zlib.error as exc:
                    raise ResponseTooLargeError(f"Error al descomprimir deflate: {exc}") from exc
            if len(out) > max_decompressed_bytes or decompressor.unconsumed_tail:
                raise ResponseTooLargeError(
                    f"Cuerpo descomprimido excede {max_decompressed_bytes} B (posible deflate bomb)"
                )
            return out, wire_bytes

        if wire_bytes > max_decompressed_bytes:
            raise ResponseTooLargeError(f"Cuerpo excede {max_decompressed_bytes} B")
        return bytes(raw_chunks), wire_bytes

    # Fallback seguro para mocks o encodings gestionados por urllib3/requests
    for chunk in resp.iter_content(chunk_size=16384):
        if not chunk:
            continue
        raw_chunks.extend(chunk)
        if len(raw_chunks) > max_decompressed_bytes:
            raise ResponseTooLargeError(f"Cuerpo excede {max_decompressed_bytes} B")
    data = bytes(raw_chunks)
    return data, len(data)


def assert_safe_xml_bytes(content: bytes) -> None:
    """Rechaza documentos XML con declaraciones DOCTYPE o ENTITY (XXE / Billion Laughs)."""
    # Inspeccionar el prologo y cabecera amplia donde aparecen declaraciones DTD/ENTITY
    head = content[:65536]
    if _UNSAFE_XML_PATTERN.search(head):
        raise UnsafeXmlError("XML rechazado: contiene declaración DOCTYPE o ENTITY no permitida")


def sanitize_article_url(raw_url: str | None) -> str | None:
    """Acepta únicamente enlaces HTTP/HTTPS válidos; rechaza javascript:, data:, vbscript:, etc."""
    if not raw_url or not isinstance(raw_url, str):
        return None
    cleaned = raw_url.strip()
    if not cleaned or any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        return None
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        return None
    if not parsed.netloc:
        return None
    return cleaned


def safe_path_within(base_dir: Path, relative_name: str) -> Path:
    """Resuelve una ruta relativa garantizando que permanezca dentro de base_dir (anti path traversal)."""
    base_resolved = base_dir.resolve()
    target = (base_resolved / relative_name).resolve()
    try:
        target.relative_to(base_resolved)
    except ValueError as exc:
        raise ValueError(f"Ruta fuera del directorio permitido: {relative_name!r}") from exc
    return target
