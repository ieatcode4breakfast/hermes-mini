"""Model favorites: the Model sheet's star list, kept in one small JSON file under ``data/hermes-mini``.

These import the real ``dashboard/plugin_api.py`` and call the routes through the actual FastAPI router, with a
``TestClient``. Every test runs against a disposable ``HERMES_HOME``.
"""

from __future__ import annotations

import json
import unittest

from tests.support import DASHBOARD, DisposableHome, load_module

try:  # Hermes ships FastAPI; a bare harness may not
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    HAVE_FASTAPI = True
except Exception:  # noqa: BLE001
    HAVE_FASTAPI = False

URL = "/api/plugins/hermes-mini/model-favorites"


def build_app():
    """Mount the plugin router at its real prefix on a throwaway FastAPI app."""
    module = load_module("hermes_dashboard_plugin_hermes-mini", DASHBOARD / "plugin_api.py")
    app = FastAPI()
    app.include_router(module.router, prefix="/api/plugins/hermes-mini")
    return app, module


@unittest.skipUnless(HAVE_FASTAPI, "FastAPI is not installed in this environment")
class ModelFavoritesRouteTest(DisposableHome):
    def setUp(self):
        super().setUp()
        self.app, self.api = build_app()
        self.client = TestClient(self.app, raise_server_exceptions=False)

    def store(self):
        return self.api._model_favorites_path()

    def test_a_missing_file_reads_as_an_empty_list(self):
        self.assertFalse(self.store().exists())
        res = self.client.get(URL)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"items": []})

    def test_a_corrupt_or_wrong_shaped_file_reads_as_an_empty_list(self):
        path = self.store()
        path.parent.mkdir(parents=True, exist_ok=True)
        for text in ("{not json", json.dumps(["nope"]), json.dumps({"items": "nope"})):
            with self.subTest(text=text):
                path.write_text(text, encoding="utf-8")
                self.assertEqual(self.client.get(URL).json(), {"items": []})

    def test_put_then_get_round_trips_outside_the_plugin(self):
        items = [
            {"provider": "opencode-go", "model": "go/one"},
            {"provider": "nous", "model": "nous/one"},
        ]
        res = self.client.put(URL, json={"items": items})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"items": items})
        self.assertEqual(self.client.get(URL).json(), {"items": items})
        path = self.store()
        self.assertEqual(path, self.home / "data" / "hermes-mini" / "model-favorites.json")
        self.assertFalse(str(path).startswith(str(DASHBOARD)))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"items": items})
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual([p.name for p in path.parent.iterdir() if ".tmp" in p.name], [])

    def test_pairs_are_deduplicated_and_keep_their_first_position(self):
        res = self.client.put(URL, json={"items": [
            {"provider": "a", "model": "one"},
            {"provider": "b", "model": "two"},
            {"provider": "a", "model": "one"},
        ]})
        self.assertEqual(
            res.json(),
            {"items": [{"provider": "a", "model": "one"}, {"provider": "b", "model": "two"}]},
        )

    def test_the_list_is_capped_at_two_hundred(self):
        items = [{"provider": "p", "model": f"m{index}"} for index in range(260)]
        res = self.client.put(URL, json={"items": items})
        self.assertEqual(res.status_code, 200)
        body = res.json()["items"]
        self.assertEqual(len(body), 200)
        self.assertEqual(body[0], {"provider": "p", "model": "m0"})
        self.assertEqual(body[-1], {"provider": "p", "model": "m199"})
        self.assertEqual(len(self.client.get(URL).json()["items"]), 200)

    def test_put_rejects_malformed_pairs_without_writing(self):
        for payload in (
            {},
            {"items": "nope"},
            {"items": [None]},
            {"items": [{"provider": "a"}]},
            {"items": [{"provider": 1, "model": "m"}]},
            {"items": [{"provider": "", "model": "m"}]},
            {"items": [{"provider": "a", "model": "   "}]},
            {"items": [{"provider": "a" * 201, "model": "m"}]},
            {"items": [{"provider": "a", "model": "m" * 201}]},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.client.put(URL, json=payload).status_code, 400)
        self.assertEqual(self.client.get(URL).json(), {"items": []})
        self.assertFalse(self.store().exists())

    def test_invalid_json_is_a_bad_request(self):
        res = self.client.put(URL, content="{", headers={"Content-Type": "application/json"})
        self.assertEqual(res.status_code, 400)

    def test_a_file_holding_other_shapes_reads_only_valid_pairs(self):
        path = self.store()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"items": [
            {"provider": "a", "model": "one"},
            {"provider": "a", "model": "one"},
            {"provider": "b", "model": ""},
            "junk",
            {"provider": "  c  ", "model": " two "},
        ]}), encoding="utf-8")
        self.assertEqual(self.client.get(URL).json(), {"items": [
            {"provider": "a", "model": "one"},
            {"provider": "c", "model": "two"},
        ]})


if __name__ == "__main__":
    unittest.main()
