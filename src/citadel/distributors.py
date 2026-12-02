"""Part data from distributors: DigiKey Product Information v4 and the Mouser Search API.

Both are free services used with the user's own keys (config.toml [datasheets], or the
environment). They give what a distributor knows about a manufacturer part number: its
datasheet links, product page, and a few parametrics (package, temperature range,
lifecycle). Keys never go into messages, logs or cached files; the OAuth token is kept
in memory only. A distributor is skipped, not failed, when its key is missing.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from urllib.parse import quote

import httpx

from . import paths
from .config import DatasheetsConfig

MOUSER_API = "https://api.mouser.com/api/v1/search/partnumber"
ORDER = ("digikey", "mouser")


class DistributorError(Exception):
    """A distributor could not be asked or did not answer (the message holds no key)."""


@dataclass
class Part:
    source: str  # digikey | mouser
    mpn: str
    manufacturer: str = ""
    datasheet_urls: list[str] = field(default_factory=list)
    product_url: str = ""
    package: str = ""
    temp_range: str = ""
    lifecycle: str = ""
    description: str = ""
    attributes: dict[str, str] = field(default_factory=dict)

    def parametrics(self) -> dict:
        """What goes in the record: the distributor's own words, empty fields left out."""
        data = {
            "source": self.source,
            "package": self.package,
            "temp_range": self.temp_range,
            "lifecycle": self.lifecycle,
            "description": self.description,
            "product_url": self.product_url,
        }
        return {k: v for k, v in data.items() if v}


def absolute(url: str) -> str:
    url = (url or "").strip()
    return "https:" + url if url.startswith("//") else url


class Distributors:
    def __init__(self, config: DatasheetsConfig, transport: httpx.BaseTransport | None = None):
        self.config = config
        self.client = httpx.Client(
            headers={"User-Agent": paths.USER_AGENT},
            timeout=30,
            follow_redirects=True,
            transport=transport,
        )
        self._token = ""

    def close(self) -> None:
        self.client.close()

    # -- keys ------------------------------------------------------------------------

    def _digikey_keys(self) -> tuple[str, str]:
        return (
            self.config.digikey_client_id or os.environ.get("DIGIKEY_CLIENT_ID", ""),
            self.config.digikey_client_secret or os.environ.get("DIGIKEY_CLIENT_SECRET", ""),
        )

    def _mouser_key(self) -> str:
        return self.config.mouser_api_key or os.environ.get("MOUSER_API_KEY", "")

    def configured(self, name: str) -> bool:
        if name == "digikey":
            return all(self._digikey_keys())
        return bool(self._mouser_key())

    def lookup(self, name: str, mpn: str) -> Part | None:
        """The distributor's record of mpn, None when it has none or has no key set."""
        if not self.configured(name):
            return None
        return self._digikey(mpn) if name == "digikey" else self._mouser(mpn)

    # -- DigiKey ---------------------------------------------------------------------

    def _digikey_headers(self) -> dict:
        client_id, secret = self._digikey_keys()
        if not self._token:
            try:
                response = self.client.post(
                    f"{self.config.digikey_api}/v1/oauth2/token",
                    data={
                        "client_id": client_id,
                        "client_secret": secret,
                        "grant_type": "client_credentials",
                    },
                )
            except httpx.HTTPError as error:
                raise DistributorError(f"digikey: {type(error).__name__}") from error
            if response.status_code != 200:
                raise DistributorError(f"digikey: sign-in refused ({response.status_code})")
            self._token = response.json().get("access_token", "")
        return {
            "Authorization": f"Bearer {self._token}",
            "X-DIGIKEY-Client-Id": client_id,
            "X-DIGIKEY-Locale-Site": "US",
            "X-DIGIKEY-Locale-Language": "en",
            "X-DIGIKEY-Locale-Currency": "USD",
        }

    def _digikey_get(self, mpn: str, what: str) -> dict | None:
        url = f"{self.config.digikey_api}/products/v4/search/{quote(mpn, safe='')}/{what}"
        try:
            response = self.client.get(url, headers=self._digikey_headers())
        except httpx.HTTPError as error:
            raise DistributorError(f"digikey: {type(error).__name__}") from error
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise DistributorError(f"digikey: {what} answered {response.status_code}")
        try:
            return response.json()
        except ValueError:
            return None

    def _digikey(self, mpn: str) -> Part | None:
        details = self._digikey_get(mpn, "productdetails")
        product = (details or {}).get("Product") or {}
        if not product:
            return None
        urls = [absolute(product.get("DatasheetUrl", ""))]
        try:
            media = self._digikey_get(mpn, "media") or {}
        except DistributorError:
            media = {}  # the datasheet link of the details still stands
        for link in media.get("MediaLinks") or []:
            if "datasheet" in str(link.get("MediaType", "")).lower():
                urls.append(absolute(link.get("Url", "")))
        attributes = {
            str(p.get("ParameterText", "")): str(p.get("ValueText", ""))
            for p in product.get("Parameters") or []
            if p.get("ParameterText")
        }
        description = product.get("Description") or {}
        return Part(
            source="digikey",
            mpn=product.get("ManufacturerProductNumber") or mpn,
            manufacturer=(product.get("Manufacturer") or {}).get("Name", ""),
            datasheet_urls=_unique(urls),
            product_url=absolute(product.get("ProductUrl", "")),
            package=attributes.get("Package / Case")
            or attributes.get("Supplier Device Package", ""),
            temp_range=attributes.get("Operating Temperature", ""),
            lifecycle=(product.get("ProductStatus") or {}).get("Status", ""),
            description=description.get("DetailedDescription")
            or description.get("ProductDescription", ""),
            attributes=attributes,
        )

    # -- Mouser ----------------------------------------------------------------------

    def _mouser(self, mpn: str) -> Part | None:
        try:
            response = self.client.post(
                MOUSER_API,
                params={"apiKey": self._mouser_key()},
                json={"SearchByPartRequest": {"mouserPartNumber": mpn, "partSearchOptions": ""}},
            )
        except httpx.HTTPError as error:
            raise DistributorError(f"mouser: {type(error).__name__}") from error  # URL has key
        if response.status_code != 200:
            raise DistributorError(f"mouser: answered {response.status_code}")
        try:
            body = response.json()
        except ValueError:
            return None
        parts = (body.get("SearchResults") or {}).get("Parts") or []
        wanted = _norm(mpn)
        exact = [p for p in parts if _norm(p.get("ManufacturerPartNumber", "")) == wanted]
        chosen = (exact or parts or [None])[0]
        if not chosen:
            return None
        attributes = {
            str(a.get("AttributeName", "")): str(a.get("AttributeValue", ""))
            for a in chosen.get("ProductAttributes") or []
            if a.get("AttributeName")
        }
        low, high = (
            attributes.get("Minimum Operating Temperature", ""),
            attributes.get("Maximum Operating Temperature", ""),
        )
        return Part(
            source="mouser",
            mpn=chosen.get("ManufacturerPartNumber") or mpn,
            manufacturer=chosen.get("Manufacturer", ""),
            datasheet_urls=_unique([absolute(chosen.get("DataSheetUrl", ""))]),
            product_url=absolute(chosen.get("ProductDetailUrl", "")),
            package=attributes.get("Package / Case", ""),
            temp_range=f"{low} to {high}" if low and high else "",
            lifecycle=chosen.get("LifecycleStatus", ""),
            description=chosen.get("Description", ""),
            attributes=attributes,
        )


def _unique(urls: list[str]) -> list[str]:
    seen: list[str] = []
    for url in urls:
        if url and url not in seen:
            seen.append(url)
    return seen


def _norm(mpn: str) -> str:
    return "".join(c for c in mpn.casefold() if c.isalnum())
