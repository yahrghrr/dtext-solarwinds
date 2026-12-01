"""Minimal client for the SolarWinds Information Service (SWIS) REST/JSON API.

SWIS is the API that sits in front of the SolarWinds Platform (Orion) database. It is served
by every SolarWinds Platform main polling engine / additional web server on TCP 17774 at

    https://<server>:17774/SolarWinds/InformationService/v3/Json/

and is queried with SWQL (SolarWinds Query Language, a read-only SQL dialect). The account used
needs to be a SolarWinds Platform (Orion) web console account; a read-only account is sufficient.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

DEFAULT_PORT = 17774
QUERY_PATH = "/SolarWinds/InformationService/v3/Json/Query"

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class SwisError(Exception):
    """Raised when SWIS returns an error or cannot be reached."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code

    @property
    def is_auth_error(self) -> bool:
        return self.status_code in (401, 403)


def is_safe_identifier(value: str) -> bool:
    """True if value can be safely embedded as a SWQL identifier (e.g. a custom property name)."""
    return bool(_IDENTIFIER_RE.match(value or ""))


def build_base_url(host: str, port: int | None) -> str:
    """Normalise user input such as 'orion', 'orion:17774' or 'https://orion:17774/'."""
    host = (host or "").strip().rstrip("/")
    if not host:
        msg = "SolarWinds host must not be empty"
        raise ValueError(msg)
    scheme = "https"
    if "://" in host:
        scheme, host = host.split("://", 1)
    host = host.split("/", 1)[0]
    # Respect an explicit port in the host field unless it is an IPv6 literal without brackets.
    has_port = "]:" in host if host.startswith("[") else host.count(":") == 1
    if not has_port:
        host = f"{host}:{port or DEFAULT_PORT}"
    return f"{scheme}://{host}"


class SwisClient:
    def __init__(
        self,
        host: str,
        user: str,
        password: str,
        port: int | None = DEFAULT_PORT,
        verify_ssl: bool | str = False,
        timeout: float = 60,
        proxy: str | None = None,
        logger: logging.Logger | None = None,
        session: requests.Session | None = None,
    ):
        self.base_url = build_base_url(host, port)
        self.timeout = timeout
        self.logger = logger or logging.getLogger(__name__)
        self.session = session or requests.Session()
        self.session.auth = (user, password)
        self.session.verify = verify_ssl
        self.session.headers.update({"Content-Type": "application/json", "Accept": "application/json"})
        if proxy:
            self.session.proxies = {"http": proxy, "https": proxy}
        retry = Retry(total=2, backoff_factor=1, status_forcelist=(502, 503, 504), allowed_methods=None)
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.session.mount("http://", HTTPAdapter(max_retries=retry))
        if verify_ssl is False:
            # SWIS ships with a self-signed certificate. Silence the per-request warning; the
            # choice to skip verification is explicit in the monitoring configuration.
            import urllib3  # noqa: PLC0415

            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    def query(self, swql: str, parameters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Run a SWQL query and return the result rows."""
        body = {"query": swql, "parameters": parameters or {}}
        self.logger.debug(f"SWQL @ {self.base_url}: {swql} {parameters or ''}")
        try:
            response = self.session.post(self.base_url + QUERY_PATH, json=body, timeout=self.timeout)
        except requests.RequestException as e:
            msg = f"Cannot reach SWIS at {self.base_url}: {e}"
            raise SwisError(msg) from e

        if response.status_code >= 400:
            raise SwisError(_error_message(response), response.status_code)
        try:
            payload = response.json()
        except ValueError as e:
            msg = f"SWIS returned a non-JSON response (HTTP {response.status_code})"
            raise SwisError(msg, response.status_code) from e
        return payload.get("results", [])

    def query_paged(
        self,
        swql: str,
        order_by: str,
        page_size: int = 5000,
        parameters: dict[str, Any] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Run a SWQL query in pages using 'ORDER BY ... WITH ROWS a TO b'.

        `swql` must not contain its own ORDER BY clause.
        """
        start = 1
        while True:
            end = start + page_size - 1
            rows = self.query(f"{swql} ORDER BY {order_by} WITH ROWS {start} TO {end}", parameters)
            yield from rows
            if len(rows) < page_size:
                return
            start = end + 1

    def test_connection(self) -> None:
        self.query("SELECT TOP 1 NodeID FROM Orion.Nodes")

    def close(self) -> None:
        self.session.close()


def _error_message(response: requests.Response) -> str:
    detail = ""
    try:
        data = response.json()
        detail = data.get("Message") or data.get("message") or ""
    except ValueError:
        detail = response.text[:500]
    if response.status_code in (401, 403):
        return f"SWIS authentication failed (HTTP {response.status_code}). Check user name/password. {detail}"
    return f"SWIS query failed (HTTP {response.status_code}): {detail}".strip()
