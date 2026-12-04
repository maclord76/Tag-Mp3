import unittest
from unittest.mock import Mock, patch

from resize_covers import get_discogs_cover
from style import get_discogs_genre_and_style
from web_requests import DiscogsAuthenticationError, DiscogsLookupError, WebRequests, verify_discogs_token


class Clock:
    def __init__(self):
        self.now = 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def response(code, data=None, *, headers=None, content=b""):
    result = Mock(status_code=code, headers=headers or {}, content=content)
    result.json.return_value = data
    return result


class WebRequestsTest(unittest.TestCase):
    def test_token_check_verifies_the_search_endpoint_without_logging_the_token(self):
        test_token = "jeton-de-test"
        with patch("web_requests.requests.get", side_effect=[
            response(200, {"results": []}),
            response(401, {"message": f"Jeton refusé : {test_token}"}),
        ]) as get:
            verify_discogs_token(test_token)
            with self.assertRaisesRegex(DiscogsAuthenticationError, "Recherche Discogs") as caught:
                verify_discogs_token(test_token)
        self.assertNotIn(test_token, str(caught.exception))
        for call in get.call_args_list:
            self.assertEqual(call.args[0], "https://api.discogs.com/database/search")
            self.assertEqual(call.kwargs["headers"]["Authorization"], f"Discogs token={test_token}")
            self.assertNotIn(test_token, str(call.kwargs["params"]))

    def test_genre_and_cover_share_the_discogs_request_delay(self):
        clock = Clock()
        calls = []
        release = "https://api.discogs.com/releases/1"
        image = "https://i.discogs.com/front.jpg"
        search_result = {"results": [{"resource_url": release}]}
        replies = iter([
            response(200, search_result),
            response(200, {"tracklist": [{"title": "Titre"}], "genres": ["Rock"], "styles": ["Punk"]}),
            response(200, search_result),
            response(200, {"images": [{"type": "primary", "resource_url": image}]}),
            response(200, content=b"image"),
        ])

        def get(url, **kwargs):
            calls.append((clock.now, url, kwargs["headers"]))
            return next(replies)

        with patch("web_requests.time", clock), patch("web_requests.requests.get", side_effect=get):
            web = WebRequests(3, discogs_token="jeton-de-test")
            self.assertEqual(get_discogs_genre_and_style("Artiste", "Titre", 3, web=web), ("Rock", "Punk"))
            self.assertEqual(get_discogs_cover("Artiste", "Titre", 3, web=web), b"image")

        self.assertEqual([at for at, _, _ in calls], [0, 3, 6, 9, 9])
        self.assertTrue(all(headers["Authorization"] == "Discogs token=jeton-de-test" for _, _, headers in calls[:4]))
        self.assertNotIn("Authorization", calls[-1][2])

    def test_missing_or_refused_token_stops_discogs_requests_in_the_batch(self):
        url = "https://api.discogs.com/database/search"
        with patch("web_requests.requests.get", return_value=response(401)) as get:
            for token in ("", "jeton-refuse"):
                with self.subTest(token=token):
                    web = WebRequests(2, discogs_token=token)
                    for _ in range(3):
                        with self.assertRaises(DiscogsLookupError):
                            web.discogs_get(url)
                    self.assertNotIn("jeton-refuse", web.discogs_error)
            get.assert_called_once()

    def test_http_429_waits_for_retry_after(self):
        clock = Clock()
        times = []
        replies = iter([response(429, headers={"Retry-After": "9"}), response(200)])

        def get(*args, **kwargs):
            times.append(clock.now)
            return next(replies)

        with patch("web_requests.time", clock), patch("web_requests.requests.get", side_effect=get):
            web = WebRequests(2, discogs_token="jeton-de-test")
            web.discogs_get("https://api.discogs.com/database/search", retry_delay=4)
        self.assertEqual(times, [0, 9])

    def test_resume_waits_before_the_first_request_to_a_site(self):
        clock = Clock()
        with patch("web_requests.time", clock), patch("web_requests.requests.get"):
            web = WebRequests(2, resumed=True)
            web.get("https://musicbrainz.org/ws/2/recording")
            self.assertEqual(clock.now, 2)
            web.get("https://musicbrainz.org/ws/2/recording/123")
            self.assertEqual(clock.now, 4)


if __name__ == "__main__":
    unittest.main()
