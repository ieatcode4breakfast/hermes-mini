"""Web Push: opt-in key creation, subscription validation, SSRF gates and safe degradation.

No network call is made: the sender is never started, and the HTTP post is replaced by a recorder in
the one test that inspects headers. The tests assert the rules that matter — a key exists only after
an explicit opt-in, and only known push endpoints are accepted.
"""

from __future__ import annotations

import unittest
from unittest import mock

from tests.support import DASHBOARD, DisposableHome, load_module, load_push

try:
    import fastapi  # noqa: F401 - needed to import the plugin router

    HAVE_FASTAPI = True
except Exception:  # noqa: BLE001
    HAVE_FASTAPI = False


class PushKeyTest(DisposableHome):
    def setUp(self):
        super().setUp()
        self.push = load_push()

    def test_import_and_probe_create_nothing(self):
        before = self.snapshot_tree(self.home)
        self.assertTrue(self.push.crypto_available())
        self.assertFalse(self.push.keys_exist())
        self.assertIsNone(self.push.public_key_b64url())
        self.assertEqual(self.snapshot_tree(self.home), before)

    def test_opt_in_creates_the_key_outside_the_package(self):
        key = self.push.ensure_public_key_b64url()
        self.assertTrue(key)
        self.assertTrue(self.push.keys_exist())
        key_file = self.home / "data" / "hermes-mini" / "push" / "vapid_private.pem"
        self.assertTrue(key_file.is_file())
        self.assertEqual(key_file.stat().st_mode & 0o777, 0o600)
        # A second read is stable, not regenerated.
        self.assertEqual(self.push.public_key_b64url(), key)

    def test_notify_does_nothing_until_opted_in(self):
        before = self.snapshot_tree(self.home)
        self.assertFalse(self.push.notify("reply", "x", "y", "session", "tag"))
        self.assertEqual(self.snapshot_tree(self.home), before)

    def test_public_key_is_a_p256_point(self):
        key = self.push.ensure_public_key_b64url()
        raw = self.push.b64url_decode(key)
        self.assertEqual(len(raw), 65)
        self.assertEqual(raw[0], 0x04)


class NoRetractionTest(DisposableHome):
    """Notifications are never retracted by the server: a reply records nothing for a later read to act on."""

    def setUp(self):
        super().setUp()
        self.push = load_push()
        self.push.ensure_public_key_b64url()
        self.sent = []
        put = mock.patch.object(self.push._queue, "put_nowait", side_effect=self.sent.append)
        start = mock.patch.object(self.push, "_ensure_sender")
        put.start(); start.start()
        self.addCleanup(put.stop); self.addCleanup(start.stop)

    def test_a_reply_queues_one_push_and_writes_no_shown_record(self):
        self.assertTrue(self.push.notify("reply", "Mini", "hi", "chat-a", "reply:chat-a"))
        self.assertEqual([item["kind"] for item in self.sent], ["reply"])
        self.assertFalse(hasattr(self.push, "dismiss"))
        self.assertFalse((self.home / "data" / "hermes-mini" / "push" / "shown.json").exists())


@unittest.skipUnless(HAVE_FASTAPI, "FastAPI is not installed in this environment")
class EndpointGateTest(DisposableHome):
    """The accepted push hosts are the security boundary: this route must not POST anywhere else."""

    def setUp(self):
        super().setUp()
        self.api = load_module("hermes_dashboard_plugin_hermes-mini", DASHBOARD / "plugin_api.py")

    def test_only_known_push_services_are_allowed(self):
        allowed = [
            "https://fcm.googleapis.com/fcm/send/abc",
            "https://updates.push.services.mozilla.com/wpush/v2/xyz",
            "https://web.push.apple.com/QG9",
            "https://wns2-par02p.notify.windows.com/w/?token=x",
        ]
        refused = [
            "http://fcm.googleapis.com/fcm/send/abc",
            "https://evil.example.com/push",
            "https://fcm.googleapis.com.evil.example.com/x",
            "https://notify.windows.com.evil.example/x",
            "",
        ]
        for endpoint in allowed:
            self.assertTrue(self.api._endpoint_allowed(endpoint), endpoint)
        for endpoint in refused:
            self.assertFalse(self.api._endpoint_allowed(endpoint), endpoint)

    def test_subscription_rejects_a_bad_key_shape(self):
        good = {
            "endpoint": "https://fcm.googleapis.com/fcm/send/abc",
            "keys": {"p256dh": "AAAA", "auth": "AAAA"},
        }
        self.assertIsNone(self.api._subscription_from_body(good, "ua"))

    def test_subscription_entry_requires_endpoint_and_keys(self):
        push = load_push()
        with self.assertRaises(ValueError):
            push.add_subscription({"endpoint": "", "keys": {}})


class VapidSubjectTest(DisposableHome):
    def setUp(self):
        super().setUp()
        self.push = load_push()

    def test_subject_is_the_configured_contact_else_the_reserved_fallback(self):
        self.assertEqual(self.push.vapid_subject(), self.push.SUB_FALLBACK)
        settings = self.core.load_settings()
        settings["push"]["contact"] = "https://contact.example.com"
        self.core.save_settings(settings)
        self.assertEqual(self.push.vapid_subject(), "https://contact.example.com")

    def test_subject_is_https_with_a_host_and_no_identity(self):
        subject = self.push.vapid_subject()
        self.assertTrue(subject.startswith("https://"))
        self.assertGreater(len(subject), len("https://"))
        self.assertNotIn("@", subject)
        self.assertNotIn("localhost", subject)

    def test_vapid_headers_carry_the_key_and_a_subject(self):
        self.push.ensure_public_key_b64url()
        headers = self.push.vapid_headers("https://fcm.googleapis.com/x")
        self.assertTrue(headers["Authorization"].startswith("vapid t="))
        self.assertIn(", k=", headers["Authorization"])
        self.assertEqual(headers["Content-Encoding"], "aes128gcm")


class PushCacheAndClientTest(DisposableHome):
    """A6: path-aware cache invalidation on HERMES_HOME change; M5: single reused httpx.Client in _drain."""

    def setUp(self):
        super().setUp()
        self.push = load_push()

    def test_subscriptions_and_muted_caches_invalidate_when_hermes_home_changes(self):
        import os
        import tempfile
        from pathlib import Path

        sub = {
            "endpoint": "https://fcm.googleapis.com/fcm/send/sub-a",
            "keys": {"p256dh": "AAAA", "auth": "BBBB"},
        }
        self.push.add_subscription(sub)
        self.push.set_muted("chat-a", True)
        self.assertEqual(len(self.push.list_subscriptions()), 1)
        self.assertTrue(self.push.is_muted("chat-a"))

        with tempfile.TemporaryDirectory() as other_dir:
            prev_home = os.environ.get("HERMES_HOME")
            os.environ["HERMES_HOME"] = other_dir
            try:
                self.assertEqual(self.push.list_subscriptions(), [])
                self.assertFalse(self.push.is_muted("chat-a"))
                self.assertEqual(self.push.get_muted_sessions(), [])
                self.push.set_muted("chat-b", True)
                self.assertEqual(self.push.get_muted_sessions(), ["chat-b"])
                self.assertFalse((Path(other_dir) / "data" / "hermes-mini" / "push" / "subscriptions.json").exists())
            finally:
                if prev_home is None:
                    os.environ.pop("HERMES_HOME", None)
                else:
                    os.environ["HERMES_HOME"] = prev_home

        # Switching back restores the original profile's cached/persisted state without cross-contamination.
        self.assertEqual([s["endpoint"] for s in self.push.list_subscriptions()], [sub["endpoint"]])
        self.assertTrue(self.push.is_muted("chat-a"))
        self.assertFalse(self.push.is_muted("chat-b"))

    def test_drain_reuses_one_httpx_client_and_closes_on_shutdown(self):
        import queue as queue_mod
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        ua_key = ec.generate_private_key(ec.SECP256R1())
        ua_pub = self.push.b64url_encode(
            ua_key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        )
        auth_b64 = self.push.b64url_encode(b"0123456789abcdef")

        created_clients = []

        class FakeClient:
            def __init__(self, timeout=None):
                self.timeout = timeout
                self.posts = []
                self.closed = False
                created_clients.append(self)

            def post(self, endpoint, content=None, headers=None):
                self.posts.append((endpoint, content, headers))
                return type("Resp", (), {"status_code": 201})()

            def close(self):
                self.closed = True

        fake_httpx = type("FakeHttpx", (), {"Client": FakeClient})
        self.push.ensure_public_key_b64url()
        self.push.add_subscription({
            "endpoint": "https://fcm.googleapis.com/fcm/send/sub-1",
            "keys": {"p256dh": ua_pub, "auth": auth_b64},
        })
        self.push.add_subscription({
            "endpoint": "https://fcm.googleapis.com/fcm/send/sub-2",
            "keys": {"p256dh": ua_pub, "auth": auth_b64},
        })

        test_q = queue_mod.Queue()
        test_q.put({"kind": "reply", "title": "Mini", "body": "one"})
        test_q.put({"kind": "reply", "title": "Mini", "body": "two"})
        test_q.put(None)

        with (
            mock.patch.object(self.push, "_queue", test_q),
            mock.patch.dict("sys.modules", {"httpx": fake_httpx}),
        ):
            self.push._drain()

        self.assertEqual(len(created_clients), 1)
        client = created_clients[0]
        self.assertEqual(client.timeout, 10.0)
        self.assertEqual(len(client.posts), 4)  # 2 messages x 2 subscriptions
        self.assertTrue(client.closed)


if __name__ == "__main__":
    unittest.main()
