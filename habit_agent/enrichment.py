"""Safe, local-first enrichment for explicitly approved LPRM links.

The enrichment worker is deliberately separate from the Feishu monitor.  It
has no Feishu, inbox, browser, or bot credentials, fetches only configured
public HTTPS hosts, and keeps page text in memory only.  Its persistent result
is a small, explainable *linked resource type*—not a copy of a page and not a
claim about how the user spent time.
"""

from __future__ import annotations

from dataclasses import dataclass
from html.parser import HTMLParser
import http.client
import ipaddress
import socket
import ssl
from typing import Callable, Mapping, Optional, Protocol, Sequence, Tuple
from urllib.parse import SplitResult, urljoin, urlsplit, urlunsplit

from .config import EnrichmentConfig, ResourceTypeDefinition


_REDIRECTS = {301, 302, 303, 307, 308}
_PERMANENTLY_BLOCKED_SUFFIXES = (
    "feishu.cn",
    "larksuite.com",
    "larkoffice.com",
    "drive.google.com",
    "docs.google.com",
    "dropbox.com",
    "notion.so",
    "notion.site",
    "box.com",
    "bit.ly",
    "tinyurl.com",
    "t.co",
    "url.cn",
)


class ContentFetchError(RuntimeError):
    """A compact, non-sensitive failure reason suitable for the local ledger."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class LinkMetadata:
    """Ephemeral public metadata extracted from a bounded HTML response."""

    title: str
    description: str
    source_domain: str


@dataclass(frozen=True)
class LinkClassification:
    """The small, durable result of one link classification."""

    resource_type: Optional[str]
    color: Optional[str]
    confidence: str
    method: str

    @property
    def status(self) -> str:
        return "classified" if self.resource_type else "unknown"


class ContentFetcher(Protocol):
    """Port that makes the service testable without a network connection."""

    def fetch(self, url: str) -> LinkMetadata:
        ...


class _MetadataParser(HTMLParser):
    """Extract only the text required for local rules, with tight caps."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._in_title = False
        self._title_parts: list[str] = []
        self._description = ""

    def handle_starttag(self, tag: str, attrs) -> None:  # type: ignore[override]
        attributes = {str(key).lower(): str(value or "") for key, value in attrs}
        lowered = tag.lower()
        if lowered == "title":
            self._in_title = True
        if lowered != "meta" or self._description:
            return
        name = attributes.get("name", "").lower()
        property_name = attributes.get("property", "").lower()
        if name == "description" or property_name in {"og:description", "twitter:description"}:
            self._description = _compact_text(attributes.get("content", ""))

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title and sum(len(part) for part in self._title_parts) < 600:
            self._title_parts.append(data)

    @property
    def title(self) -> str:
        return _compact_text(" ".join(self._title_parts))

    @property
    def description(self) -> str:
        return self._description[:800]


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connect to a prevalidated public IP while preserving hostname TLS checks."""

    def __init__(self, host: str, address: str, timeout: float) -> None:
        super().__init__(host=host, port=443, timeout=timeout, context=ssl.create_default_context())
        self._address = address

    def connect(self) -> None:
        raw_socket = socket.create_connection((self._address, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw_socket, server_hostname=self.host)
        except Exception:
            raw_socket.close()
            raise


class SafeLinkFetcher:
    """Fetch bounded metadata from an allowlisted public HTTPS host.

    This worker never uses a browser, follows no script/meta refresh/image
    resource, sends no cookies/referer/authorization, and validates every
    redirect before connecting to a pinned public IP address.
    """

    def __init__(
        self,
        settings: EnrichmentConfig,
        *,
        resolver: Callable[..., Sequence[Tuple]] = socket.getaddrinfo,
    ) -> None:
        self.settings = settings
        self._resolver = resolver

    def fetch(self, url: str) -> LinkMetadata:
        current_url = url
        for redirect_count in range(4):
            parsed, address = self._validated_target(current_url)
            connection = _PinnedHTTPSConnection(parsed.hostname or "", address, self.settings.fetch_timeout_seconds)
            try:
                connection.request(
                    "GET",
                    _request_target(parsed),
                    headers={
                        "Accept": "text/html,application/xhtml+xml",
                        "Accept-Encoding": "identity",
                        "User-Agent": self.settings.user_agent,
                    },
                )
                response = connection.getresponse()
                if response.status in _REDIRECTS:
                    location = response.getheader("Location")
                    if not location:
                        raise ContentFetchError("invalid_redirect")
                    if redirect_count >= 3:
                        raise ContentFetchError("too_many_redirects")
                    current_url = urljoin(current_url, location)
                    continue
                if response.status >= 400:
                    raise ContentFetchError("http_%s" % response.status)
                if response.status < 200 or response.status >= 300:
                    raise ContentFetchError("unexpected_http_status")
                content_type = _content_type(response.getheader("Content-Type", ""))
                if content_type not in {"text/html", "application/xhtml+xml"}:
                    raise ContentFetchError("unsupported_content_type")
                encoding = response.getheader("Content-Encoding", "").strip().lower()
                if encoding and encoding != "identity":
                    raise ContentFetchError("compressed_response")
                declared_size = response.getheader("Content-Length")
                if declared_size and declared_size.isdigit() and int(declared_size) > self.settings.max_response_bytes:
                    raise ContentFetchError("response_too_large")
                body = response.read(self.settings.max_response_bytes + 1)
                if len(body) > self.settings.max_response_bytes:
                    raise ContentFetchError("response_too_large")
                parser = _MetadataParser()
                parser.feed(body.decode(_charset(response.getheader("Content-Type", "")), errors="replace"))
                parser.close()
                return LinkMetadata(
                    title=parser.title,
                    description=parser.description,
                    source_domain=(parsed.hostname or "").lower(),
                )
            except ContentFetchError:
                raise
            except (http.client.HTTPException, OSError, socket.timeout, ssl.SSLError, UnicodeError, ValueError) as error:
                raise ContentFetchError("network_error") from error
            finally:
                connection.close()
        raise ContentFetchError("too_many_redirects")

    def _validated_target(self, value: str) -> tuple[SplitResult, str]:
        if not value or len(value) > 2048 or any(ord(character) < 32 for character in value):
            raise ContentFetchError("invalid_url")
        try:
            parsed = urlsplit(value)
        except ValueError as error:
            raise ContentFetchError("invalid_url") from error
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            raise ContentFetchError("https_required")
        if parsed.username or parsed.password:
            raise ContentFetchError("credentialed_url")
        if parsed.query:
            raise ContentFetchError("query_url_blocked")
        try:
            port = parsed.port
        except ValueError as error:
            raise ContentFetchError("invalid_url") from error
        if port not in {None, 443}:
            raise ContentFetchError("nonstandard_port")
        hostname = parsed.hostname.rstrip(".").lower()
        try:
            ipaddress.ip_address(hostname)
        except ValueError:
            pass
        else:
            raise ContentFetchError("ip_literal_host")
        if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith((".localhost", ".local")):
            raise ContentFetchError("private_host")
        if _has_suffix(hostname, _PERMANENTLY_BLOCKED_SUFFIXES):
            raise ContentFetchError("blocked_host")
        if hostname not in self.settings.allowed_hosts:
            raise ContentFetchError("host_not_allowlisted")
        try:
            records = self._resolver(hostname, 443, type=socket.SOCK_STREAM)
        except (OSError, ValueError) as error:
            raise ContentFetchError("unresolvable_host") from error
        if not records:
            raise ContentFetchError("unresolvable_host")
        addresses = []
        for record in records:
            address = record[4][0]
            try:
                parsed_address = ipaddress.ip_address(address)
            except ValueError as error:
                raise ContentFetchError("unresolvable_host") from error
            if not parsed_address.is_global:
                raise ContentFetchError("private_host")
            addresses.append(address)
        return parsed, addresses[0]


def classify_link(
    *,
    display_text: str,
    url: str,
    metadata: Optional[LinkMetadata],
    resource_types: Mapping[str, ResourceTypeDefinition],
) -> LinkClassification:
    """Classify only when URL/title/page metadata provide a usable signal."""

    domain = metadata.source_domain if metadata else _domain(url)
    known_type = _known_resource_type(domain, resource_types)
    if known_type:
        definition = resource_types[known_type]
        return LinkClassification(
            resource_type=known_type,
            color=definition.color,
            confidence="high",
            method="host_rule",
        )

    metadata_title = metadata.title if metadata else ""
    metadata_description = metadata.description if metadata else ""
    haystack = " ".join((display_text, url, metadata_title, metadata_description)).lower()
    ranked: list[tuple[int, str]] = []
    for name, definition in resource_types.items():
        matches = sum(1 for keyword in definition.keywords if keyword and keyword in haystack)
        if matches:
            ranked.append((matches, name))
    if not ranked:
        return LinkClassification(
            resource_type=None,
            color=None,
            confidence="none",
            method="no_reliable_signal",
        )

    matches, resource_type = max(ranked, key=lambda item: (item[0], item[1]))
    definition = resource_types[resource_type]
    return LinkClassification(
        resource_type=resource_type,
        color=definition.color,
        confidence="high" if matches >= 3 else "medium",
        method="keyword_rule",
    )


def _known_resource_type(
    domain: str, resource_types: Mapping[str, ResourceTypeDefinition]
) -> Optional[str]:
    known_sources = {
        "video": ("youtube.com", "youtu.be", "bilibili.com", "vimeo.com", "youku.com"),
        "audio": ("spotify.com", "podcasts.apple.com", "xiaoyuzhoufm.com", "xiaoyuzhou.fm", "soundcloud.com"),
        "paper": ("arxiv.org", "doi.org", "semanticscholar.org"),
        "repository": ("github.com", "gitlab.com", "huggingface.co"),
        "social": ("x.com", "twitter.com", "weibo.com"),
        "reference": ("wikipedia.org", "developer.mozilla.org", "docs.python.org"),
    }
    for resource_type, suffixes in known_sources.items():
        if resource_type in resource_types and _has_suffix(domain.lower(), suffixes):
            return resource_type
    return None


def _has_suffix(hostname: str, suffixes: Sequence[str]) -> bool:
    return any(hostname == suffix or hostname.endswith("." + suffix) for suffix in suffixes)


def _domain(url: str) -> str:
    return (urlsplit(url).hostname or "").rstrip(".").lower()


def _compact_text(value: str) -> str:
    return " ".join(value.split())[:800]


def _content_type(header: str) -> str:
    return header.split(";", 1)[0].strip().lower()


def _charset(header: str) -> str:
    for part in header.split(";")[1:]:
        key, separator, value = part.strip().partition("=")
        if separator and key.lower() == "charset":
            return value.strip().strip('"') or "utf-8"
    return "utf-8"


def _request_target(parsed: SplitResult) -> str:
    return urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
