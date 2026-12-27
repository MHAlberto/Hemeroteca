"""Hemeroteca RSS Collector Engine v2 — núcleo modular, seguro y respetuoso."""

from .security import (
    UnsafeUrlError,
    ResponseTooLargeError,
    UnsafeXmlError,
    validate_url_target,
    assert_safe_xml_bytes,
    sanitize_article_url,
    safe_path_within,
)
from .robots import PersistentRobotsCache
from .scheduler import (
    domain_group_key,
    parse_retry_after,
    parse_cache_control_max_age,
    DomainRateLimiter,
    DomainCircuitBreaker,
    compute_adaptive_interval,
)

__all__ = [
    "UnsafeUrlError",
    "ResponseTooLargeError",
    "UnsafeXmlError",
    "validate_url_target",
    "assert_safe_xml_bytes",
    "sanitize_article_url",
    "safe_path_within",
    "PersistentRobotsCache",
    "domain_group_key",
    "parse_retry_after",
    "parse_cache_control_max_age",
    "DomainRateLimiter",
    "DomainCircuitBreaker",
    "compute_adaptive_interval",
]
