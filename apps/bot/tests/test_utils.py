import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
import utils
from utils import cut_string, get_name, get_mention, format_event_date

BOT_DIR = Path(__file__).resolve().parents[1]
LINE_BREAKS = [chr(c) for c in range(0x10000) if len(f"a{chr(c)}b".splitlines()) > 1]


class TestLogger:
    @pytest.mark.parametrize("value", ["false", "true"])
    def test_info_once_after_reload(self, value):
        script = "\n".join(
            [
                "import importlib",
                "import logging",
                "import sys",
                "logging.basicConfig(level=logging.INFO, stream=sys.stdout)",
                "import utils",
                "importlib.reload(utils)",
                "assert utils.logger.level == logging.INFO",
                "assert utils.logger.propagate is False",
                "assert len(utils.logger.handlers) == 1",
                'utils.logger.info("phase1-info %s", "\\r\\nforged - ERROR - x")',
            ]
        )

        result = subprocess.run(
            [sys.executable, "-c", script],
            env={**os.environ, "LOG_JSON_FORMAT": value},
            capture_output=True,
            text=True,
            check=True,
            cwd=BOT_DIR,
        )

        lines = result.stdout.splitlines()
        assert len(lines) == 1 and result.stderr == ""
        if value == "true":
            message = json.loads(lines[0])["message"]
            assert message == "phase1-info \r\nforged - ERROR - x"
        else:
            assert lines[0].endswith(" - INFO - phase1-info \\r\\nforged - ERROR - x")

    def test_plain_formatter_keeps_traceback(self):
        try:
            raise RuntimeError("boom")
        except RuntimeError:
            exc_info = sys.exc_info()
        record = logging.LogRecord(
            "utils", logging.ERROR, "", 0, "user %s", ("a\nb",), exc_info
        )

        formatter = utils.LineSafeFormatter("%(levelname)s - %(message)s")
        lines = formatter.format(record).splitlines()

        assert lines[0] == "ERROR - user a\\nb"
        assert lines[1] == "Traceback (most recent call last):"
        assert lines[-1] == "RuntimeError: boom"

    @pytest.mark.parametrize("brk", LINE_BREAKS, ids=[hex(ord(c)) for c in LINE_BREAKS])
    def test_plain_formatter_escapes_every_line_break(self, brk):
        record = logging.LogRecord(
            "utils", logging.INFO, "", 0, "user %s", (f"a{brk}b",), None
        )

        line = utils.LineSafeFormatter("%(message)s").format(record)

        assert line.splitlines() == [line]
        assert line == "user a" + brk.encode("unicode_escape").decode("ascii") + "b"

    @pytest.mark.parametrize(
        "formatter",
        [utils.LineSafeFormatter("%(message)s"), utils.JsonFormatter()],
        ids=["plain", "json"],
    )
    def test_formatters_strip_url_queries(self, formatter):
        try:
            raise RuntimeError("bad https://ra.co/e?code=secret3#frag3")
        except RuntimeError:
            exc_info = sys.exc_info()
        record = logging.LogRecord(
            "utils",
            logging.ERROR,
            "",
            0,
            "GET %s then %s",
            ("https://dice.fm/event/x;p=1?code=secret1#frag1", "HTTP://A.b/y?secret2"),
            exc_info,
        )

        output = formatter.format(record)

        assert "https://dice.fm/event/x then http://A.b/y" in output
        assert "RuntimeError: bad https://ra.co/e" in output
        assert "secret" not in output and "frag" not in output and "p=1" not in output

    @pytest.mark.parametrize(
        "formatter",
        [utils.LineSafeFormatter("%(message)s"), utils.JsonFormatter()],
        ids=["plain", "json"],
    )
    def test_formatters_strip_queries_around_apostrophes(self, formatter):
        record = logging.LogRecord(
            "utils",
            logging.INFO,
            "",
            0,
            "GET %s and %s from %s",
            (
                "https://dice.fm/event/new-year's-eve?campaign=sample#preview",
                "https://dice.fm/event/x?token='secret123'",
                "'https://dice.fm/event/new-year's-eve?code=secret'",
            ),
            None,
        )

        output = formatter.format(record)
        if isinstance(formatter, utils.JsonFormatter):
            output = json.loads(output)["message"]

        assert output == (
            "GET https://dice.fm/event/new-year's-eve and https://dice.fm/event/x"
            " from 'https://dice.fm/event/new-year's-eve'"
        )


class TestRedactUrlForLog:
    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            ("https://ra.co/events/7?code=secret#frag", "https://ra.co/events/7"),
            ("https://dice.fm/event/x;p=1?q=2", "https://dice.fm/event/x"),
            ("https://ra.co/events/7", "https://ra.co/events/7"),
            ("https://[ra.co/events/7?code=secret", "[unparseable URL]"),
        ],
    )
    def test_strips_query_and_fragment(self, url, expected):
        assert utils.redact_url_for_log(url) == expected


URL_DOMAINS = ["ra.co", "dice.fm"]
MALFORMED = (False, None, "Malformed URL", None)
PORT_ERROR = (False, None, "URLs with explicit ports are not allowed", None)
CREDENTIALS_ERROR = (
    False,
    None,
    "URLs with authentication credentials are not allowed",
    None,
)
UNSUPPORTED = "Unsupported domain. Only ra.co, dice.fm are supported"


class TestValidateAndSanitizeUrl:
    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            (
                "https://ra.co/events/1",
                (True, "https://ra.co/events/1", None, "ra.co"),
            ),
            (
                "https://DICE.fm/event/x?y=1#z",
                (True, "https://dice.fm/event/x?y=1#z", None, "dice.fm"),
            ),
            (
                "https://DICE.fm/event/x;p?y=1#z",
                (True, "https://dice.fm/event/x;p?y=1#z", None, "dice.fm"),
            ),
            (
                "  https://ra.co/events/1\n",
                (True, "https://ra.co/events/1", None, "ra.co"),
            ),
        ],
    )
    def test_accepts(self, url, expected):
        assert utils.validate_and_sanitize_url(url, URL_DOMAINS) == expected

    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            (None, MALFORMED),
            (123, MALFORMED),
            ("", MALFORMED),
            ("   ", MALFORMED),
            ("https://[ra.co/events/1", MALFORMED),
            (
                "ra.co/events/1",
                (False, None, "URL must include a scheme (https://)", None),
            ),
            (
                "http://ra.co/events/1",
                (
                    False,
                    None,
                    "Only HTTPS URLs are allowed for security reasons",
                    None,
                ),
            ),
            ("https:///events/1", (False, None, "Invalid URL: missing domain", None)),
            ("https://ra.co:443/events/1", PORT_ERROR),
            ("https://ra.co:8080/events/1", PORT_ERROR),
            ("https://ra.co:/events/1", PORT_ERROR),
            ("https://ra.co:99999/events/1", PORT_ERROR),
            ("https://ra.co:abc/events/1", PORT_ERROR),
            ("https://@ra.co/events/1", CREDENTIALS_ERROR),
            ("https://u:p@ra.co/events/1", CREDENTIALS_ERROR),
            ("https://evil.ra.co/events/1", (False, None, UNSUPPORTED, "evil.ra.co")),
            (
                "https://ra.co.evil.com/events/1",
                (False, None, UNSUPPORTED, "ra.co.evil.com"),
            ),
            ("https://www.ra.co/events/1", (False, None, UNSUPPORTED, "www.ra.co")),
            ("https://www.dice.fm/event/x", (False, None, UNSUPPORTED, "www.dice.fm")),
        ],
    )
    def test_rejects(self, url, expected):
        assert utils.validate_and_sanitize_url(url, URL_DOMAINS) == expected

    @pytest.mark.parametrize(
        "url",
        [
            "https://[ra.co/events/1?code=secret",
            "https://ra.co\u2100secret/events/1",
        ],
    )
    def test_malformed_log_omits_url(self, url):
        with patch.object(utils.logger, "error") as error:
            assert utils.validate_and_sanitize_url(url, URL_DOMAINS) == MALFORMED

        error.assert_called_once()
        logged = " ".join(str(arg) for c in error.call_args_list for arg in c.args)
        assert "ra.co" not in logged and "secret" not in logged


class TestCutString:
    def test_cut_string_short(self):
        """Test cut_string with a string shorter than the limit"""
        result = cut_string("Hello", 10)
        assert result == "Hello"

    def test_cut_string_exact_length(self):
        """Test cut_string with a string exactly at the limit"""
        result = cut_string("Hello", 5)
        assert result == "Hello"

    def test_cut_string_too_long(self):
        """Test cut_string with a string longer than the limit"""
        result = cut_string("Hello World", 8)
        assert result == "Hello..."
        assert len(result) == 8

    def test_cut_string_empty(self):
        """Test cut_string with empty string"""
        result = cut_string("", 10)
        assert result == ""

    def test_cut_string_none(self):
        assert cut_string(None, 10) == ""


class TestGetName:
    def test_get_name_with_last_name(self):
        """Test get_name with both first and last name"""
        result = get_name("John", "Doe")
        assert result == "John Doe"

    def test_get_name_without_last_name(self):
        """Test get_name with only first name"""
        result = get_name("John", None)
        assert result == "John"

    def test_get_name_empty_first_name(self):
        """Test get_name with empty first name"""
        result = get_name("", "Doe")
        assert result == " Doe"


class TestGetMention:
    def test_get_mention(self):
        """Test get_mention HTML generation"""
        result = get_mention(123456, "John Doe")
        assert result == "<a href='tg://user?id=123456'>John Doe</a>"

    def test_get_mention_with_special_chars(self):
        """Test get_mention with special characters in name"""
        result = get_mention(123456, "John & Doe")
        assert result == "<a href='tg://user?id=123456'>John &amp; Doe</a>"

    def test_mention_tags_and_missing_name(self):
        assert get_mention(1, "<b>x</b>") == (
            "<a href='tg://user?id=1'>&lt;b&gt;x&lt;/b&gt;</a>"
        )
        assert get_mention(42, None) == "<a href='tg://user?id=42'>42</a>"


class TestFormatEventDate:
    def test_format_event_date_with_timezone(self):
        """Test format_event_date with timezone format"""
        result = format_event_date("2024-01-15T20:00:00+0000", "%Y-%m-%dT%H:%M:%S%z")
        assert result == "2024-01-15T20:00:00"

    def test_format_event_date_without_timezone(self):
        """Test format_event_date without timezone"""
        result = format_event_date("2024-01-15T20:00:00", "%Y-%m-%dT%H:%M:%S")
        assert result == "2024-01-15T20:00:00"
