"""
User()/Group() accept None since this branch, so a failed lookup or create
must return None rather than a truthy model with no uuid.
"""
import unittest

import requests_mock

import _helpers  # noqa: F401
from _helpers import make_client, API

EMAIL_URL = f"{API}/eperson/epersons/search/byEmail"
USER = {"uuid": "e1e1e1e1-0000-4000-8000-000000000001", "email": "a@b.c",
        "type": "eperson", "metadata": {}}
GROUP = {"uuid": "g1g1g1g1-0000-4000-8000-000000000001", "name": "G",
         "type": "group", "metadata": {}}


class TestGetUserByEmail(unittest.TestCase):

    def test_found_returns_user(self):
        with requests_mock.Mocker() as m:
            m.get(EMAIL_URL, json=USER)
            self.assertEqual(make_client().get_user_by_email("a@b.c").uuid, USER["uuid"])

    def test_unknown_email_or_error_returns_none(self):
        # DSpace answers an unknown email with 204 and no body
        for kwargs in ({"status_code": 204, "text": ""},
                       {"status_code": 500, "json": {"status": 500}},
                       {"status_code": 200, "text": "<html/>"}):
            with self.subTest(**kwargs), requests_mock.Mocker() as m:
                m.get(EMAIL_URL, **kwargs)
                self.assertIsNone(make_client().get_user_by_email("a@b.c"))


class TestCreateUserAndGroup(unittest.TestCase):

    def test_created_returns_model(self):
        c = make_client()
        with requests_mock.Mocker() as m:
            m.post(f"{API}/eperson/epersons", status_code=201, json=USER)
            m.post(f"{API}/eperson/groups", status_code=201, json=GROUP)
            self.assertEqual(c.create_user({"email": "a@b.c"}).uuid, USER["uuid"])
            self.assertEqual(c.create_group({"name": "G"}).uuid, GROUP["uuid"])

    def test_failed_create_returns_none(self):
        c = make_client()
        for kwargs in ({"status_code": 422, "json": {"message": "bad"}},
                       {"status_code": 500, "text": "<html/>"}):
            with self.subTest(**kwargs), requests_mock.Mocker() as m:
                m.post(f"{API}/eperson/epersons", **kwargs)
                m.post(f"{API}/eperson/groups", **kwargs)
                self.assertIsNone(c.create_user({"email": "a@b.c"}))
                self.assertIsNone(c.create_group({"name": "G"}))


if __name__ == "__main__":
    unittest.main()
