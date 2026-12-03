import asyncio
import ipaddress
import os
import tempfile
import sqlite3
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
from unittest.mock import AsyncMock, patch

from aiohttp import encode_basic_auth, web
from aiohttp.test_utils import TestClient, TestServer

import app as dashboard
from aqi_auth import SESSION_COOKIE, create_session_token

# Tests use plain HTTP, so opt out of the Secure cookie default.
CREDENTIALS = {
    "AQI_USERNAME": "alice",
    "AQI_PASSWORD": "correct horse",
    "AQI_COOKIE_INSECURE_LOCAL": "1",
}


async def shell(request):
    return web.Response(text="shell")


async def private(request):
    return web.json_response({"ok": True})


async def asset(request):
    return web.Response(text="js")


async def stream(request):
    return web.Response(text="", headers={"Cache-Control": "no-cache, no-transform"})


async def health(request):
    return web.json_response({"ok": True})


async def location(request):
    return web.json_response({"ok": True})


class MemoryStore:
    def __init__(self):
        self.values = {}

    def get_setting(self, key, default=None):
        return self.values.get(key, default)

    def set_setting(self, key, value):
        self.values[key] = value

    def increment_setting_int(self, key, amount=1):
        self.values[key] = int(self.values.get(key, 0) or 0) + amount
        return self.values[key]


class AuthApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = patch.dict(os.environ, CREDENTIALS, clear=True)
        self.env.start()
        dashboard._LOGIN_FAILURES.clear()

        self.hub = SimpleNamespace(store=MemoryStore())
        application = web.Application(middlewares=[dashboard.auth_middleware])
        application["hub"] = self.hub
        application.on_response_prepare.append(dashboard.add_security_headers)
        application.router.add_get("/", shell)
        application.router.add_get("/api/private", private)
        application.router.add_get("/api/auth/status", dashboard.handle_auth_status)
        application.router.add_post("/api/auth/login", dashboard.handle_auth_login)
        application.router.add_post("/api/auth/logout", dashboard.handle_auth_logout)
        application.router.add_get("/assets/app.js", asset)
        application.router.add_get("/api/stream", stream)
        application.router.add_get("/healthz", health)
        application.router.add_post("/api/location", location)
        self.client = TestClient(TestServer(application))
        await self.client.start_server()
        self.origin = str(self.client.make_url("/").origin())

    async def asyncTearDown(self):
        await self.client.close()
        dashboard._LOGIN_FAILURES.clear()
        self.env.stop()

    async def test_api_requires_session_but_shell_is_public(self):
        response = await self.client.get("/api/private")
        self.assertEqual(response.status, 401)
        self.assertEqual((await response.json())["error"], "auth_required")
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        self.assertIn("Content-Security-Policy", response.headers)

        shell = await self.client.get("/")
        self.assertEqual(shell.status, 200)
        self.assertEqual(shell.headers["Cache-Control"], "no-cache")

    async def test_status_reports_unauthenticated(self):
        response = await self.client.get("/api/auth/status")
        self.assertEqual(response.status, 200)
        payload = await response.json()
        self.assertTrue(payload["auth_enabled"])
        self.assertFalse(payload["authenticated"])

    async def test_login_sets_persistent_cookie_and_unlocks_api(self):
        response = await self.client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "correct horse"},
            headers={"Origin": self.origin},
        )
        self.assertEqual(response.status, 200)
        cookie = response.cookies.get(SESSION_COOKIE)
        self.assertIsNotNone(cookie)
        self.assertTrue(cookie["httponly"])
        self.assertGreater(int(cookie["max-age"]), 86_400)

        unlocked = await self.client.get("/api/private")
        self.assertEqual(unlocked.status, 200)
        self.assertEqual((await unlocked.json())["ok"], True)

        status = await self.client.get("/api/auth/status")
        self.assertTrue((await status.json())["authenticated"])

    async def test_wrong_password_is_rejected(self):
        response = await self.client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "wrong"},
            headers={"Origin": self.origin},
        )
        self.assertEqual(response.status, 401)
        self.assertEqual((await response.json())["error"], "invalid_credentials")
        self.assertIsNone(response.cookies.get(SESSION_COOKIE))

    async def test_logout_clears_the_session(self):
        await self.client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "correct horse"},
            headers={"Origin": self.origin},
        )
        self.assertEqual((await self.client.get("/api/private")).status, 200)

        response = await self.client.post(
            "/api/auth/logout", headers={"Origin": self.origin}
        )
        self.assertEqual(response.status, 200)
        cleared = response.cookies.get(SESSION_COOKIE)
        self.assertTrue(cleared is None or cleared["max-age"] == "0" or cleared.value == "")
        self.assertEqual((await self.client.get("/api/private")).status, 401)

    async def test_logout_fails_closed_when_revocation_cannot_be_saved(self):
        await self.client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "correct horse"},
            headers={"Origin": self.origin},
        )
        with patch.object(self.hub.store, "increment_setting_int", side_effect=OSError("disk full")):
            response = await self.client.post(
                "/api/auth/logout", headers={"Origin": self.origin}
            )
        self.assertEqual(response.status, 503)
        # The session must remain valid so the user can retry; a copied cookie
        # must not silently become usable again after a restart.
        self.assertEqual((await self.client.get("/api/private")).status, 200)
        self.assertEqual(self.hub.store.values, {})

    async def test_logout_requires_a_session(self):
        response = await self.client.post(
            "/api/auth/logout", headers={"Origin": self.origin}
        )
        self.assertEqual(response.status, 401)

    async def test_logout_revokes_a_copied_token(self):
        login = await self.client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "correct horse"},
            headers={"Origin": self.origin},
        )
        token = login.cookies[SESSION_COOKIE].value
        self.assertEqual(
            (
                await self.client.post(
                    "/api/auth/logout", headers={"Origin": self.origin}
                )
            ).status,
            200,
        )
        replay = await self.client.get(
            "/api/private", headers={"Cookie": f"{SESSION_COOKIE}={token}"}
        )
        self.assertEqual(replay.status, 401)

    async def test_health_requires_a_session(self):
        self.assertEqual((await self.client.get("/healthz")).status, 401)
        response = await self.client.get(
            "/healthz",
            headers={"Authorization": encode_basic_auth("alice", "correct horse")},
        )
        self.assertEqual(response.status, 200)

    async def test_logout_rejects_cross_origin_and_keeps_session(self):
        await self.client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "correct horse"},
            headers={"Origin": self.origin},
        )
        response = await self.client.post(
            "/api/auth/logout",
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(response.status, 403)
        self.assertEqual((await response.json())["error"], "invalid_origin")
        self.assertEqual((await self.client.get("/api/private")).status, 200)

    async def test_login_rejects_cross_origin(self):
        response = await self.client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "correct horse"},
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(response.status, 403)
        self.assertIsNone(response.cookies.get(SESSION_COOKIE))

    async def test_login_and_logout_require_an_origin(self):
        missing = await self.client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "correct horse"},
        )
        self.assertEqual(missing.status, 403)
        await self.client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "correct horse"},
            headers={"Origin": self.origin},
        )
        logout = await self.client.post("/api/auth/logout")
        self.assertEqual(logout.status, 403)
        self.assertEqual((await self.client.get("/api/private")).status, 200)

    async def test_login_rejects_non_object_json(self):
        response = await self.client.post(
            "/api/auth/login",
            data="[]",
            headers={"Origin": self.origin, "Content-Type": "application/json"},
        )
        self.assertEqual(response.status, 400)

    async def test_stream_keeps_no_transform_cache_header(self):
        response = await self.client.get(
            "/api/stream",
            headers={"Authorization": encode_basic_auth("alice", "correct horse")},
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-cache, no-transform")

    async def test_legacy_basic_auth_still_works(self):
        response = await self.client.get(
            "/api/private",
            headers={"Authorization": encode_basic_auth("alice", "correct horse")},
        )
        self.assertEqual(response.status, 200)

    async def test_expired_cookie_is_rejected(self):
        token, _ = create_session_token("alice", ttl=-1)
        response = await self.client.get(
            "/api/private",
            cookies={SESSION_COOKIE: token},
        )
        self.assertEqual(response.status, 401)

    async def test_login_is_rate_limited(self):
        with patch("app.LOGIN_MAX_FAILURES", 2), patch("app.asyncio.sleep", new=AsyncMock()):
            for _ in range(2):
                response = await self.client.post(
                    "/api/auth/login",
                    json={"username": "alice", "password": "wrong"},
                    headers={"Origin": self.origin},
                )
                self.assertEqual(response.status, 401)
            blocked = await self.client.post(
                "/api/auth/login",
                json={"username": "alice", "password": "correct horse"},
                headers={"Origin": self.origin},
            )
            self.assertEqual(blocked.status, 429)

    async def test_basic_auth_is_rate_limited(self):
        with patch("app.LOGIN_MAX_FAILURES", 2):
            for _ in range(2):
                wrong = await self.client.get(
                    "/api/private",
                    headers={"Authorization": encode_basic_auth("alice", "nope")},
                )
                self.assertEqual(wrong.status, 401)
            blocked = await self.client.get(
                "/api/private",
                headers={"Authorization": encode_basic_auth("alice", "correct horse")},
            )
            self.assertEqual(blocked.status, 401)

    async def test_cookie_authenticated_writes_require_same_origin(self):
        await self.client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "correct horse"},
            headers={"Origin": self.origin},
        )
        foreign = await self.client.post(
            "/api/location", json={"name": "elsewhere"},
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(foreign.status, 403)
        self.assertEqual((await foreign.json())["error"], "invalid_origin")
        no_origin = await self.client.post("/api/location", json={"name": "elsewhere"})
        self.assertEqual(no_origin.status, 403)
        good = await self.client.post(
            "/api/location", json={"name": "home"},
            headers={"Origin": self.origin},
        )
        self.assertEqual(good.status, 200)

    async def test_https_origin_is_accepted_behind_tls_proxy(self):
        await self.client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "correct horse"},
            headers={"Origin": self.origin},
        )
        # Traefik terminates TLS, so aiohttp sees an http request while the
        # browser sends https:// for the same host. The peer must be a
        # configured proxy reporting X-Forwarded-Proto: https for that to be
        # accepted; otherwise a plain-HTTP origin cannot claim https.
        host = urlsplit(self.origin).netloc
        proxy = (ipaddress.ip_network("127.0.0.0/8"),)
        with patch.object(dashboard, "TRUSTED_PROXIES", proxy):
            proxied = await self.client.post(
                "/api/location", json={"name": "home"},
                headers={"Origin": f"https://{host}", "X-Forwarded-Proto": "https"},
            )
            self.assertEqual(proxied.status, 200)
        untrusted = await self.client.post(
            "/api/location", json={"name": "home"},
            headers={"Origin": f"https://{host}"},
        )
        self.assertEqual(untrusted.status, 403)

    async def test_origin_host_case_is_ignored(self):
        await self.client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "correct horse"},
            headers={"Origin": self.origin},
        )
        host = urlsplit(self.origin).netloc.upper()
        mixed = await self.client.post(
            "/api/location", json={"name": "home"},
            headers={"Origin": f"http://{host}"},
        )
        self.assertEqual(mixed.status, 200)

    async def test_basic_auth_writes_also_require_same_origin(self):
        auth = {"Authorization": encode_basic_auth("alice", "correct horse")}
        response = await self.client.post(
            "/api/location", json={"name": "script"},
            headers={**auth, "Origin": self.origin},
        )
        self.assertEqual(response.status, 200)
        # Browsers cache Basic credentials, so a foreign Origin must be
        # rejected just as it is for cookie-authenticated writes.
        foreign = await self.client.post(
            "/api/location", json={"name": "script"},
            headers={**auth, "Origin": "https://evil.example"},
        )
        self.assertEqual(foreign.status, 403)

    async def test_spoofed_forwarded_for_cannot_evade_or_reset_bucket(self):
        with patch("app.LOGIN_MAX_FAILURES", 2), patch("app.asyncio.sleep", new=AsyncMock()):
            for index in range(2):
                wrong = await self.client.post(
                    "/api/auth/login",
                    json={"username": "alice", "password": "wrong"},
                    headers={
                        "Origin": self.origin,
                        "X-Forwarded-For": f"198.51.100.{index}",
                    },
                )
                self.assertEqual(wrong.status, 401)
            blocked = await self.client.post(
                "/api/auth/login",
                json={"username": "alice", "password": "correct horse"},
                headers={"Origin": self.origin, "X-Forwarded-For": "203.0.113.9"},
            )
            self.assertEqual(blocked.status, 429)

    async def test_one_accounts_failures_do_not_lock_another(self):
        with patch("app.LOGIN_MAX_FAILURES", 2), patch("app.asyncio.sleep", new=AsyncMock()):
            for _ in range(2):
                await self.client.post(
                    "/api/auth/login",
                    json={"username": "bob", "password": "wrong"},
                    headers={"Origin": self.origin},
                )
            good = await self.client.post(
                "/api/auth/login",
                json={"username": "alice", "password": "correct horse"},
                headers={"Origin": self.origin},
            )
            self.assertEqual(good.status, 200)

    async def test_password_spraying_across_usernames_is_throttled(self):
        # Distinct usernames must not give unlimited guesses from one address.
        # The address bucket allows 3x the per-account cap.
        with patch("app.LOGIN_MAX_FAILURES", 2), patch("app.asyncio.sleep", new=AsyncMock()):
            for index in range(6):
                wrong = await self.client.post(
                    "/api/auth/login",
                    json={"username": f"user{index}", "password": "wrong"},
                    headers={"Origin": self.origin, "X-Forwarded-For": "203.0.113.9"},
                )
                self.assertEqual(wrong.status, 401)
            blocked = await self.client.post(
                "/api/auth/login",
                json={"username": "someone-else", "password": "wrong"},
                headers={"Origin": self.origin, "X-Forwarded-For": "203.0.113.9"},
            )
            self.assertEqual(blocked.status, 429)

    async def test_origin_with_userinfo_or_cross_site_fetch_is_rejected(self):
        await self.client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "correct horse"},
            headers={"Origin": self.origin},
        )
        parsed = urlsplit(self.origin)
        for origin in (f"{parsed.scheme}://evil@{parsed.netloc}", f"{parsed.scheme}://{parsed.hostname}:443"):
            response = await self.client.post(
                "/api/location", json={"name": "elsewhere"}, headers={"Origin": origin},
            )
            self.assertEqual(response.status, 403)
        cross_site = await self.client.post(
            "/api/location", json={"name": "elsewhere"},
            headers={"Origin": self.origin, "Sec-Fetch-Site": "cross-site"},
        )
        self.assertEqual(cross_site.status, 403)
        bad_port = await self.client.post(
            "/api/location", json={"name": "elsewhere"},
            headers={"Origin": f"{parsed.scheme}://{parsed.hostname}:99999"},
        )
        self.assertEqual(bad_port.status, 403)

    async def test_hashed_assets_are_immutable(self):
        response = await self.client.get("/assets/app.js")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Cache-Control"], "public, max-age=31536000, immutable")


class ClientAddressTests(unittest.TestCase):
    class Request:
        def __init__(self, remote, forwarded=None):
            self.remote = remote
            self.headers = {"X-Forwarded-For": forwarded} if forwarded else {}

    def test_private_peer_is_not_trusted_without_configuration(self):
        request = self.Request("172.18.0.1", "203.0.113.9, 10.0.0.1")
        self.assertEqual(dashboard.client_address(request), "172.18.0.1")

    def test_ignores_forwarded_for_from_public_peer(self):
        request = self.Request("8.8.8.8", "198.51.100.7")
        self.assertEqual(dashboard.client_address(request), "8.8.8.8")

    def test_only_configured_proxy_may_set_client_address(self):
        proxy = (
            ipaddress.ip_network("172.18.0.0/16"),
            ipaddress.ip_network("10.0.0.0/8"),
        )
        with patch.object(dashboard, "TRUSTED_PROXIES", proxy):
            # The rightmost hop is a configured proxy and must be skipped;
            # keying on it would lock out every real client behind that proxy.
            trusted = self.Request("172.18.0.1", "203.0.113.9, 10.0.0.1")
            self.assertEqual(dashboard.client_address(trusted), "203.0.113.9")
            other_container = self.Request("10.0.0.5", "198.51.100.7")
            # 10.0.0.5 is now a configured proxy, so its forwarded client wins.
            self.assertEqual(dashboard.client_address(other_container), "198.51.100.7")

    def test_spoofed_xff_prefix_cannot_override_real_client(self):
        proxy = (ipaddress.ip_network("172.18.0.0/16"),)
        with patch.object(dashboard, "TRUSTED_PROXIES", proxy):
            request = self.Request("172.18.0.1", "1.2.3.4, 203.0.113.9")
            self.assertEqual(dashboard.client_address(request), "203.0.113.9")

    def test_private_client_address_is_not_discarded(self):
        # A real client on a private range must remain the throttle key; only
        # explicitly configured proxy hops are skipped.
        proxy = (ipaddress.ip_network("172.18.0.0/16"),)
        with patch.object(dashboard, "TRUSTED_PROXIES", proxy):
            request = self.Request("172.18.0.1", "1.2.3.4, 10.42.0.7")
            self.assertEqual(dashboard.client_address(request), "10.42.0.7")

    def test_malformed_forwarded_for_is_ignored(self):
        proxy = (ipaddress.ip_network("172.18.0.0/16"),)
        with patch.object(dashboard, "TRUSTED_PROXIES", proxy):
            request = self.Request("172.18.0.1", "not-an-ip")
            self.assertEqual(dashboard.client_address(request), "172.18.0.1")

    def test_multi_proxy_chain_skips_trusted_and_private_hops(self):
        proxies = (
            ipaddress.ip_network("172.18.0.0/16"),
            ipaddress.ip_network("10.0.0.0/8"),
        )
        with patch.object(dashboard, "TRUSTED_PROXIES", proxies):
            request = self.Request("10.0.0.2", "203.0.113.9, 198.51.100.4, 172.18.0.1")
            self.assertEqual(dashboard.client_address(request), "198.51.100.4")


class SessionVersionTests(unittest.TestCase):
    def test_atomic_increment_does_not_lose_updates(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = dashboard.Store(Path(tmp) / "aqi.sqlite3")
            results = [store.increment_setting_int("session_version", 1) for _ in range(8)]
            self.assertEqual(sorted(results), list(range(1, 9)))
            self.assertEqual(store.get_setting("session_version", 0), 8)


class LoginFailureMapTests(unittest.TestCase):
    def test_cap_eviction_keeps_active_lockout(self):
        with patch.object(dashboard, "LOGIN_MAX_KEYS", 2):
            now = time.time()
            dashboard._LOGIN_FAILURES.clear()
            dashboard._LOGIN_FAILURES["active"] = [now]
            dashboard._LOGIN_FAILURES["old"] = [now - dashboard.LOGIN_WINDOW_SECONDS - 60]
            try:
                dashboard.note_login_failure("newcomer")
                self.assertIn("active", dashboard._LOGIN_FAILURES)
                self.assertNotIn("old", dashboard._LOGIN_FAILURES)
                self.assertIn("newcomer", dashboard._LOGIN_FAILURES)
            finally:
                dashboard._LOGIN_FAILURES.clear()

    def test_cap_refuses_to_evict_when_every_bucket_is_active(self):
        with patch.object(dashboard, "LOGIN_MAX_KEYS", 2):
            now = time.time()
            dashboard._LOGIN_FAILURES.clear()
            dashboard._LOGIN_FAILURES["a"] = [now]
            dashboard._LOGIN_FAILURES["b"] = [now]
            try:
                dashboard.note_login_failure("c")
                self.assertIn("a", dashboard._LOGIN_FAILURES)
                self.assertIn("b", dashboard._LOGIN_FAILURES)
                self.assertNotIn("c", dashboard._LOGIN_FAILURES)
                # The overflow bucket keeps the limiter enabled when full.
                self.assertIn(dashboard.OVERFLOW_FAILURE_KEY, dashboard._LOGIN_FAILURES)
            finally:
                dashboard._LOGIN_FAILURES.clear()


class StoreSampleTimeTests(unittest.TestCase):
    def test_state_poll_does_not_rewrite_sample_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = dashboard.Store(Path(tmp) / "aqi.sqlite3")
            try:
                sample_ts = 1_700_000_000
                store.record(42, "mqtt", {}, ts=sample_ts)
                recorded_at = store.latest()["recorded_at"]
                store.update_state({"is_on": True, "source": "rest"}, ts=sample_ts + 30)
                self.assertEqual(store.latest()["recorded_at"], recorded_at)
                self.assertTrue(store.latest()["is_on"])
            finally:
                store.close()


class ForwardedProtoTests(unittest.TestCase):
    class Request:
        def __init__(self, remote, forwarded_proto, secure=False):
            self.remote = remote
            self.secure = secure
            self.headers = {"X-Forwarded-Proto": forwarded_proto}

    def test_ignores_forwarded_proto_from_untrusted_peer(self):
        with patch.object(dashboard, "TRUSTED_PROXIES", (ipaddress.ip_network("172.18.0.0/16"),)):
            self.assertFalse(dashboard.request_is_https(
                self.Request("8.8.8.8", "https")
            ))
            self.assertTrue(dashboard.request_is_https(
                self.Request("172.18.0.1", "https")
            ))

    def test_trusts_only_rightmost_forwarded_proto(self):
        with patch.object(dashboard, "TRUSTED_PROXIES", (ipaddress.ip_network("172.18.0.0/16"),)):
            # A client-supplied leftmost value cannot claim https; only the
            # hop appended by the trusted edge (rightmost) is honoured.
            self.assertFalse(dashboard.request_is_https(
                self.Request("172.18.0.1", "https, http")
            ))
            self.assertTrue(dashboard.request_is_https(
                self.Request("172.18.0.1", "http, https")
            ))

    def test_direct_tls_is_always_https(self):
        self.assertTrue(dashboard.request_is_https(
            self.Request("8.8.8.8", "http", secure=True)
        ))


class SessionActiveTests(unittest.TestCase):
    def test_stream_check_does_not_clear_basic_failure_bucket(self):
        with patch.dict(os.environ, CREDENTIALS, clear=True):
            auth = encode_basic_auth("alice", "correct horse")
            request = SimpleNamespace(
                headers={"Authorization": auth}, cookies={}, app={}, secure=True,
            )
            request.app["hub"] = SimpleNamespace(store=MemoryStore())
            dashboard._LOGIN_FAILURES.clear()
            dashboard._LOGIN_FAILURES[f"1.2.3.4|alice"] = [__import__("time").time()]
            try:
                self.assertTrue(dashboard.session_active(request))
                self.assertIn("1.2.3.4|alice", dashboard._LOGIN_FAILURES)
            finally:
                dashboard._LOGIN_FAILURES.clear()


class StreamRevocationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = patch.dict(os.environ, CREDENTIALS, clear=True)
        self.env.start()
        dashboard._LOGIN_FAILURES.clear()
        self.hub = SimpleNamespace(
            subscribers=set(),
            snapshot=lambda: {"status": {"mqtt": "connected"}},
            store=MemoryStore(),
        )
        application = web.Application(middlewares=[dashboard.auth_middleware])
        application["hub"] = self.hub
        application["session_version"] = 0
        application.router.add_get("/api/stream", dashboard.handle_stream)
        application.router.add_post("/api/auth/login", dashboard.handle_auth_login)
        application.router.add_post("/api/auth/logout", dashboard.handle_auth_logout)
        self.application = application
        self.client = TestClient(TestServer(application))
        await self.client.start_server()
        self.origin = str(self.client.make_url("/").origin())

    async def asyncTearDown(self):
        await self.client.close()
        dashboard._LOGIN_FAILURES.clear()
        self.env.stop()

    async def test_open_stream_stops_after_session_revocation(self):
        login = await self.client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "correct horse"},
            headers={"Origin": self.origin},
        )
        self.assertEqual(login.status, 200)

        response = await self.client.session.get(str(self.client.make_url("/api/stream")))
        self.assertEqual(response.status, 200)
        async def next_event():
            while True:
                line = await asyncio.wait_for(response.content.readline(), 3)
                if line.startswith(b"data:"):
                    return line

        try:
            self.assertIn(b"snapshot", await next_event())
            # Sign out while this stream is still open: the server advances the
            # revocation generation, which must terminate the live feed.
            logout = await self.client.post("/api/auth/logout", headers={"Origin": self.origin})
            self.assertEqual(logout.status, 200)
            for queue in list(self.hub.subscribers):
                await queue.put({"type": "reading", "data": {"pm25": 12}})
            # A message queued before revocation must not be delivered after it.
            self.assertIn(b"session_expired", await next_event())
        finally:
            response.release()


class _FakeConn:
    def __init__(self, store):
        self.store = store

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def execute(self, *args, **kwargs):
        return self

    def fetchone(self):
        return None


class SecretStore:
    def __init__(self):
        self.values = {}
        self.conn = _FakeConn(self)

    def get_setting(self, key, default=None):
        return self.values.get(key, default)

    def set_setting(self, key, value):
        self.values[key] = value


class SessionSecretTests(unittest.TestCase):
    def test_generated_secret_is_persisted(self):
        with patch.dict(os.environ, {}, clear=True):
            store = SecretStore()
            dashboard.ensure_session_secret(store)
            first = os.environ["AQI_SESSION_SECRET"]
            self.assertGreaterEqual(len(first), 32)
            self.assertEqual(store.values["session_secret"], first)

            del os.environ["AQI_SESSION_SECRET"]
            dashboard.ensure_session_secret(store)
            self.assertEqual(os.environ["AQI_SESSION_SECRET"], first)

    def test_explicit_secret_wins(self):
        with patch.dict(os.environ, {"AQI_SESSION_SECRET": "x" * 40}, clear=True):
            store = SecretStore()
            dashboard.ensure_session_secret(store)
            self.assertEqual(os.environ["AQI_SESSION_SECRET"], "x" * 40)
            self.assertEqual(store.values, {})


class SessionVersionTests(unittest.TestCase):
    def test_concurrent_increments_are_strictly_increasing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "aqi.sqlite3"

            # Initialize the schema once, then give each worker its own
            # connection to the same file, as separate processes would. A plain
            # read-then-write would hand out duplicate +1 values here.
            bootstrap = dashboard.Store(path)
            bootstrap.close()

            def worker(_):
                store = object.__new__(dashboard.Store)
                store.conn = sqlite3.connect(path, timeout=10, check_same_thread=False)
                try:
                    store.conn.execute("PRAGMA busy_timeout=10000")
                    return [
                        store.increment_setting_int("session_version", 1)
                        for _ in range(6)
                    ]
                finally:
                    store.close()

            with ThreadPoolExecutor(max_workers=4) as pool:
                results = [value for chunk in pool.map(worker, range(4)) for value in chunk]
            self.assertEqual(sorted(results), list(range(1, 25)))

            verify = dashboard.Store(path)
            try:
                self.assertEqual(verify.get_setting("session_version", 0), 24)
            finally:
                verify.close()


if __name__ == "__main__":
    unittest.main()
