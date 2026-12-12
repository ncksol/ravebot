import logging, datetime, sys, json
import html
import re
from urllib.parse import urlparse, urlunparse

from settings import LoggingConfiguration

_LOG_URL = re.compile(r"https?://[^\s<>\"]+", re.IGNORECASE)
_LINE_BREAKS = {
    ord(c): c.encode("unicode_escape").decode("ascii")
    for c in "\r\n\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"
}


def _redact_log_url(match: re.Match) -> str:
    url, suffix = match.group(), ""
    # Apostrophes are valid inside URLs, so only a closing quote that pairs with an
    # opening quote right before the URL stays outside it.
    start = match.start()
    if start and match.string[start - 1] == "'" and url.endswith("'"):
        url, suffix = url[:-1], "'"
    return redact_url_for_log(url) + suffix


def strip_log_urls(text: str) -> str:
    """Drop parameters, queries and fragments from URLs in log text."""
    return _LOG_URL.sub(_redact_log_url, text)


# Custom JSON formatter for structured logging
class JsonFormatter(logging.Formatter):
    def format(self, record):
        log_data = {
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": strip_log_urls(record.getMessage()),
        }
        if record.exc_info:
            log_data["exception"] = self.formatException(record.exc_info)
        return json.dumps(log_data)

    def formatException(self, ei):
        return strip_log_urls(super().formatException(ei))


class LineSafeFormatter(logging.Formatter):
    """Plain-text formatter that keeps each record's message line on one line."""

    def formatMessage(self, record):
        line = strip_log_urls(super().formatMessage(record))
        return line.translate(_LINE_BREAKS)

    def formatException(self, ei):
        return strip_log_urls(super().formatException(ei))


# Set up the logger
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
logger.propagate = False

if not logger.handlers:
    handler = logging.StreamHandler(sys.stdout)
    handler.setLevel(logging.DEBUG)

    if LoggingConfiguration.json_format:
        formatter = JsonFormatter()
    else:
        formatter = LineSafeFormatter(
            "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
        )

    handler.setFormatter(formatter)

    logger.addHandler(handler)


def cut_string(string: str | None, length: int) -> str:
    if string is None:
        return ""
    if len(string) > length:
        string = string[: length - 3] + "..."
    return string


def get_name(first_name: str, last_name: str) -> str:
    if last_name is not None:
        return f"{first_name} {last_name}"
    return first_name


def get_mention(user_id: int, name: str | None) -> str:
    text = html.escape(str(user_id if name is None else name), quote=True)
    return f"<a href='tg://user?id={str(user_id)}'>{text}</a>"


def format_event_date(date: str, format: str) -> str:
    return datetime.datetime.strptime(date, format).strftime("%Y-%m-%dT%H:%M:%S")


def redact_url_for_log(url: str) -> str:
    """Return the URL without parameters, query or fragment, for logging."""
    try:
        parsed = urlparse(url)
        return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))
    except (ValueError, AttributeError, TypeError):
        return "[unparseable URL]"


def validate_and_sanitize_url(
    url: str, allowed_domains: list
) -> tuple[bool, str | None, str | None, str | None]:
    """
    Validates and sanitizes a URL for security.

    Args:
        url: The URL to validate
        allowed_domains: List of allowed domains (e.g., ['ra.co', 'dice.fm'])

    Returns:
        tuple: (is_valid: bool, sanitized_url: str or None, error_message: str or None, domain: str or None)
    """
    try:
        # Parse the URL
        parsed = urlparse(url.strip())

        # Check if URL has a scheme
        if not parsed.scheme:
            return (False, None, "URL must include a scheme (https://)", None)

        # Validate that the scheme is https
        if parsed.scheme.lower() != "https":
            return (
                False,
                None,
                "Only HTTPS URLs are allowed for security reasons",
                None,
            )

        # Check if URL has a domain
        if not parsed.netloc:
            return (False, None, "Invalid URL: missing domain", None)

        # Reject URLs with user authentication (e.g., user@domain or user:pass@domain)
        if parsed.username or parsed.password:
            return (
                False,
                None,
                "URLs with authentication credentials are not allowed",
                None,
            )

        # Extract hostname (without port) for domain validation
        # This prevents bypass attempts with ports like ra.co:8080 or subdomains
        hostname = parsed.hostname
        if not hostname:
            return (False, None, "Invalid URL: missing hostname", None)

        hostname = hostname.lower()

        # Validate domain exactly matches (no subdomain bypass)
        if hostname not in allowed_domains:
            return (
                False,
                None,
                f"Unsupported domain. Only {', '.join(allowed_domains)} are supported",
                hostname,
            )

        # Sanitize the URL by reconstructing it with validated components
        sanitized_url = urlunparse(
            (
                parsed.scheme.lower(),
                parsed.netloc.lower(),
                parsed.path,
                parsed.params,
                parsed.query,
                parsed.fragment,
            )
        )

        return (True, sanitized_url, None, hostname)

    except (ValueError, AttributeError) as e:
        # ValueError: from urlparse if URL is malformed
        # AttributeError: if parsed components are not as expected
        logger.error(f"URL validation error: {e}")
        return (False, None, "Malformed URL", None)
