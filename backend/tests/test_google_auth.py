import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import httpx

import main
from auth import find_or_create_google_user, find_user, verify_password


class GoogleAuthTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = patch.dict(os.environ, {
            "LOCALMIND_DB_PATH": str(Path(directory.name) / "users.db"),
            "LOCALMIND_SESSION_SECRET": "test-secret",
        }, clear=True)
        settings.start()
        self.addCleanup(settings.stop)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://test"
        )
        self.addAsyncCleanup(self.client.aclose)

    async def test_disabled_google_does_not_change_offline_auth(self):
        config = await self.client.get("/api/auth/google/config")
        self.assertEqual(config.json(), {"enabled": False, "client_id": ""})
        response = await self.client.post("/api/auth/google", json={"credential": "token"})
        self.assertEqual(response.status_code, 503)
        self.assertEqual((await self.client.post("/api/auth/signup", json={
            "username": "Mahi", "password": "a-long-password"
        })).status_code, 201)

    async def test_hosted_google_client_id_is_public_and_optional_locally(self):
        os.environ["VERCEL"] = "1"
        config = (await self.client.get("/api/auth/google/config")).json()
        self.assertTrue(config["enabled"])
        self.assertEqual(config["client_id"], main.HOSTED_GOOGLE_CLIENT_ID)

    async def test_google_account_is_stable_and_not_password_linked(self):
        id1, username1 = find_or_create_google_user("stable-google-sub", "Mahi")
        id2, username2 = find_or_create_google_user("stable-google-sub", "Changed name")
        self.assertEqual((id1, username1), (id2, username2))
        self.assertNotEqual(id1, find_or_create_google_user("another-sub", "Mahi")[0])
        self.assertFalse(verify_password("anything", find_user(username1)[2]))

    async def test_verified_google_token_creates_regular_session(self):
        os.environ["GOOGLE_CLIENT_ID"] = "example-client-id"
        google = types.ModuleType("google")
        auth = types.ModuleType("google.auth")
        transport = types.ModuleType("google.auth.transport")
        requests = types.ModuleType("google.auth.transport.requests")
        requests.Request = Mock(return_value=object())
        oauth2 = types.ModuleType("google.oauth2")
        token = types.ModuleType("google.oauth2.id_token")
        token.verify_oauth2_token = Mock(return_value={
            "sub": "stable-sub", "email_verified": True, "given_name": "Mahi"
        })
        transport.requests = requests
        oauth2.id_token = token
        auth.transport = transport
        google.auth = auth
        google.oauth2 = oauth2
        modules = {"google": google, "google.auth": auth, "google.auth.transport": transport,
                   "google.auth.transport.requests": requests, "google.oauth2": oauth2,
                   "google.oauth2.id_token": token}
        with patch.dict(sys.modules, modules):
            config = await self.client.get("/api/auth/google/config")
            self.assertTrue(config.json()["enabled"])
            response = await self.client.post("/api/auth/google", json={"credential": "signed-token"})
            self.assertEqual(response.status_code, 200)
            token.verify_oauth2_token.assert_called_once()
            self.assertEqual(token.verify_oauth2_token.call_args.args[2], "example-client-id")
            self.assertIn("httponly", response.headers["set-cookie"].lower())
            self.assertEqual((await self.client.get("/api/auth/me")).json(), response.json())
            await self.client.post("/api/auth/logout")
            self.assertEqual((await self.client.get("/api/auth/me")).status_code, 401)
            token.verify_oauth2_token.side_effect = ValueError("bad token")
            self.assertEqual((await self.client.post("/api/auth/google", json={
                "credential": "invalid"
            })).status_code, 401)
