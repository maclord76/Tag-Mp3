import os
import time
from urllib.parse import urlsplit

import requests


class DiscogsLookupError(Exception):
    """La réponse de Discogs ne permet pas de terminer la recherche."""


class DiscogsAuthenticationError(DiscogsLookupError):
    """Un jeton personnel est nécessaire pour poursuivre les recherches."""


class WebRequests:
    """Espace les requêtes vers un même service pendant un traitement."""

    def __init__(self, delay, *, discogs_token=None, resumed=False):
        self.delay = max(0, delay)
        self.discogs_token = (
            os.environ.get("DISCOGS_TOKEN", "") if discogs_token is None else discogs_token
        ).strip()
        self.discogs_error = ""
        self.next_request = {}
        self.started_at = time.monotonic() if resumed else None

    def get(self, url, **kwargs):
        host = urlsplit(url).hostname
        delay = max(self.delay, 1) if host == "musicbrainz.org" else self.delay
        earliest = self.started_at + delay if self.started_at is not None else 0
        remaining = self.next_request.get(host, earliest) - time.monotonic()
        if remaining > 0:
            time.sleep(remaining)
        try:
            return requests.get(url, **kwargs)
        finally:
            self.next_request[host] = time.monotonic() + delay

    def discogs_get(self, url, *, params=None, retry_delay=None):
        endpoint = urlsplit(url)
        if endpoint.scheme != "https" or endpoint.netloc != "api.discogs.com":
            raise DiscogsLookupError("Discogs : adresse de fiche invalide")
        if not self.discogs_token:
            self.discogs_error = "Discogs exige un jeton personnel. Renseignez « Jeton Discogs » (ou DISCOGS_TOKEN)."
        if self.discogs_error:
            raise DiscogsAuthenticationError(self.discogs_error)
        headers = {
            "User-Agent": "Tagger/1.0",
            "Authorization": f"Discogs token={self.discogs_token}",
        }
        response = self.get(url, params=params, headers=headers, timeout=10, allow_redirects=False)
        if response.status_code == 429 and retry_delay is not None:
            retry_after = response.headers.get("Retry-After", "")
            wait = max(retry_delay, int(retry_after)) if retry_after.isdecimal() else retry_delay
            time.sleep(wait)
            response = self.get(url, params=params, headers=headers, timeout=10, allow_redirects=False)
        if response.status_code == 401:
            self.discogs_error = "Discogs a refusé le jeton (HTTP 401). Vérifiez « Jeton Discogs » (ou DISCOGS_TOKEN)."
            raise DiscogsAuthenticationError(self.discogs_error)
        return response
