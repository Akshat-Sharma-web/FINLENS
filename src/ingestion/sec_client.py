"""Reusable SEC EDGAR API client for FINLENS."""

import logging
import time
from pathlib import Path

import requests
from dotenv import dotenv_values


logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class SECClient:
    """Retrieve public financial data from SEC EDGAR."""

    def __init__(self):
        config = dotenv_values(PROJECT_ROOT / ".env")

        self.base_url = config.get(
            "SEC_BASE_URL",
            "https://data.sec.gov"
        ).rstrip("/")

        self.user_agent = config.get("SEC_USER_AGENT", "")
        self.timeout = int(
            config.get("SEC_REQUEST_TIMEOUT", 30)
        )
        self.requests_per_second = float(
            config.get("SEC_REQUESTS_PER_SECOND", 5)
        )

        if (
            not self.user_agent
            or "your_email@example.com" in self.user_agent
        ):
            raise ValueError(
                "Configure SEC_USER_AGENT in the .env file."
            )

        if not 0 < self.requests_per_second <= 10:
            raise ValueError(
                "SEC request rate must be greater than 0 "
                "and no more than 10 requests per second."
            )

        if self.timeout <= 0:
            raise ValueError("Request timeout must be positive.")

        self.request_interval = 1 / self.requests_per_second
        self.last_request_time = 0.0

        self.session = requests.Session()

        self.session.headers.update({
            "User-Agent": self.user_agent,
            "Accept": "application/json"
        })

    def _rate_limit(self):
        """Enforce a minimum interval between requests."""

        elapsed = time.monotonic() - self.last_request_time

        if elapsed < self.request_interval:
            time.sleep(self.request_interval - elapsed)

        self.last_request_time = time.monotonic()

    def _get(self, url):
        """Execute an HTTP GET request with controlled retries."""

        max_attempts = 4
        retryable_statuses = {429, 500, 502, 503, 504}

        for attempt in range(1, max_attempts + 1):

            self._rate_limit()

            logger.info(
                "Requesting SEC resource: %s (attempt %s/%s)",
                url, attempt, max_attempts
            )

            delay = min(2 ** attempt, 60)

            try:
                response = self.session.get(
                    url,
                    timeout=self.timeout
                )

                if response.status_code in retryable_statuses:

                    if attempt == max_attempts:
                        response.raise_for_status()

                    retry_after = response.headers.get(
                        "Retry-After"
                    )

                    if retry_after:
                        try:
                            delay = max(delay, int(retry_after))
                        except ValueError:
                            from email.utils import parsedate_to_datetime
                            from datetime import datetime, timezone

                            try:
                                retry_time = parsedate_to_datetime(
                                    retry_after
                                )
                                if retry_time.tzinfo is None:
                                    retry_time = retry_time.replace(
                                        tzinfo=timezone.utc
                                    )
                                delay = max(
                                    delay,
                                    (retry_time - datetime.now(
                                        timezone.utc
                                    )).total_seconds()
                                )
                            except (ValueError, TypeError, OverflowError):
                                pass

                    logger.warning(
                        "SEC returned HTTP %s. Retrying in %.1f seconds.",
                        response.status_code, delay
                    )

                    response.close()

                else:
                    response.raise_for_status()
                    return response.json()

            except (
                requests.ConnectionError,
                requests.Timeout
            ) as error:

                if attempt == max_attempts:
                    raise

                logger.warning(
                    "Network error: %s. Retrying in %.1f seconds.",
                    error, delay
                )

            time.sleep(delay)


    @staticmethod
    def normalize_cik(cik):
        """Convert a CIK into SEC's ten-digit format."""

        cik = str(cik).strip()

        if (
            not cik.isascii()
            or not cik.isdigit()
            or len(cik) > 10
            or int(cik) == 0
        ):
            raise ValueError(f"Invalid CIK: {cik}")

        return cik.zfill(10)

    def get_company_facts(self, cik):
        """Retrieve structured XBRL financial facts."""

        cik = self.normalize_cik(cik)

        url = (
            f"{self.base_url}/api/xbrl/"
            f"companyfacts/CIK{cik}.json"
        )

        return self._get(url)

    def get_company_submissions(self, cik):
        """Retrieve company metadata and filing history."""

        cik = self.normalize_cik(cik)

        url = (
            f"{self.base_url}/submissions/"
            f"CIK{cik}.json"
        )

        return self._get(url)

    def get_company_tickers(self):
        """Retrieve the SEC ticker-to-CIK mapping."""

        url = "https://www.sec.gov/files/company_tickers.json"

        return self._get(url)

    def close(self):
        """Release HTTP session resources."""

        self.session.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
