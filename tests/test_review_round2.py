"""
Second-round review fixes on the shared client surface (PR #25).
"""
import threading
import unittest
import uuid as uuid_mod
from unittest import mock

import requests_mock

import _helpers  # noqa: F401
from _helpers import make_client, API, ITEM_UUID, COLLECTION_UUID
from dspace_rest_client import client as client_module
from dspace_rest_client.client import DSpaceClient
from dspace_rest_client.models import (
    Bitstream, Bundle, Collection, Community, DSpaceObject, Group, Item, User)


class TestUuidArguments(unittest.TestCase):

    def test_non_string_that_prints_as_a_uuid_is_rejected(self):
        class Sneaky:
            def __str__(self):
                return ITEM_UUID
        c = make_client()
        with requests_mock.Mocker() as m:
            for value in (Sneaky(), 12345, b"11111111-1111-1111-1111-111111111111"):
                with self.subTest(value=value):
                    self.assertIsNone(c.get_item(value))
            self.assertEqual(m.call_count, 0)

    def test_uuid_object_is_accepted(self):
        c = make_client()
        with requests_mock.Mocker() as m:
            m.get(f"{API}/core/items/{ITEM_UUID}", json={"uuid": ITEM_UUID, "name": "T"})
            self.assertEqual(c.get_item(uuid_mod.UUID(ITEM_UUID)).uuid, ITEM_UUID)


class TestCsrfRetryOnNonJson403(unittest.TestCase):
    """A proxy can replace the JSON body of a 403 while DSpace still sends the
    rotated token; the token header alone marks a CSRF failure."""

    def _check(self, method, call):
        c = make_client()
        url = f"{API}/core/items/{ITEM_UUID}"
        with requests_mock.Mocker() as m:
            getattr(m, method)(url, [
                {"status_code": 403, "text": "<html>Forbidden</html>",
                 "headers": {"DSPACE-XSRF-TOKEN": "rotated"}},
                {"status_code": 200, "json": {"uuid": ITEM_UUID}},
            ])
            r = call(c, url)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(m.call_count, 2)
            self.assertEqual(m.request_history[1].headers["X-XSRF-Token"], "rotated")

    def test_every_write_method_retries(self):
        cases = (
            ("post", lambda c, u: c.api_post(u, None, {})),
            ("post", lambda c, u: c.api_post_uri(u, None, "x")),
            ("put", lambda c, u: c.api_put(u, None, {})),
            ("put", lambda c, u: c.api_put_uri(u, None, "x")),
            ("delete", lambda c, u: c.api_delete(u, None)),
        )
        for method, call in cases:
            with self.subTest(method=method):
                self._check(method, call)

    def test_403_without_token_or_csrf_message_is_not_retried(self):
        c = make_client()
        url = f"{API}/core/items/{ITEM_UUID}"
        with requests_mock.Mocker() as m:
            m.post(url, status_code=403, text="<html>Forbidden</html>")
            self.assertEqual(c.api_post(url, None, {}).status_code, 403)
            self.assertEqual(m.call_count, 1)


class TestLastErrPerThread(unittest.TestCase):

    def test_a_thread_sees_only_its_own_failure(self):
        # a worker's failed fetch must not show up as last_err for a caller on
        # another thread whose own request succeeded before it
        c = make_client()
        ok_url, bad_url = f"{API}/core/items/ok", f"{API}/core/items/bad"
        seen = {}

        def failing():
            c.fetch_resource(bad_url)
            seen["worker"] = c.last_err

        with requests_mock.Mocker() as m:
            m.get(bad_url, status_code=500, text="boom")
            m.get(ok_url, json={"uuid": "x"})
            self.assertEqual(c.fetch_resource(ok_url), {"uuid": "x"})
            t = threading.Thread(target=failing)
            t.start()
            t.join(5)
        self.assertEqual(seen["worker"].status_code, 500)
        self.assertIsNone(c.last_err)


class TestCreateWithUnparseableBody(unittest.TestCase):

    def test_201_without_json_returns_none_not_typeerror(self):
        c = make_client()
        with requests_mock.Mocker() as m:
            m.post(f"{API}/eperson/epersons", status_code=201, text="")
            m.post(f"{API}/eperson/groups", status_code=201, text="<html/>")
            self.assertIsNone(c.create_user({"email": "a@b.c"}))
            self.assertIsNone(c.create_group({"name": "G"}))


class TestCollectionSelectors(unittest.TestCase):

    def test_uuid_wins_over_community(self):
        # a deleted community's collections list 404s; with a uuid given that
        # 404 must never be reported as "this collection does not exist"
        c = make_client()
        com = Community({"uuid": "c1", "_links": {"collections": {
            "href": f"{API}/core/communities/c1/collections"}}})
        with requests_mock.Mocker() as m:
            m.get(f"{API}/core/collections/{COLLECTION_UUID}",
                  json={"uuid": COLLECTION_UUID, "name": "Col"})
            out = c.get_collections(uuid=COLLECTION_UUID, community=com)
            self.assertEqual([x.uuid for x in out], [COLLECTION_UUID])
            self.assertEqual(m.call_count, 1)


class TestFailureMessage(unittest.TestCase):

    def test_non_json_200_names_the_problem_not_http_none(self):
        c = make_client()
        with requests_mock.Mocker() as m:
            m.get(f"{API}/core/collections", text="<html>maintenance</html>")
            with self.assertRaises(RuntimeError) as ctx:
                c.get_collections(page=0)
        self.assertIn("invalid or non-JSON response", str(ctx.exception))
        self.assertNotIn("HTTP None", str(ctx.exception))


class TestOptionalSolr(unittest.TestCase):

    def test_failing_solr_init_keeps_rest_client_usable(self):
        fake = mock.MagicMock()
        fake.Solr.side_effect = TypeError("unexpected auth type")
        with mock.patch.dict("sys.modules", {"pysolr": fake}):
            with self.assertLogs("dspace.client", level="WARNING"):
                c = DSpaceClient(API, "u", "p")
        self.assertIsNone(c.solr)


class TestDsoCopy(unittest.TestCase):

    def test_copy_keeps_embedded_and_resource_policies(self):
        src = DSpaceObject({"uuid": "u1", "name": "n", "metadata": {},
                            "_links": {"self": {"href": "h"}},
                            "_embedded": {"owningCollection": {"uuid": "c"}},
                            "resourcePolicies": [{"id": 1}]})
        copied = DSpaceObject(dso=src)
        self.assertEqual(copied.embedded, src.embedded)
        self.assertIsNot(copied.embedded, src.embedded)
        self.assertEqual(copied.resourcePolicies, [{"id": 1}])
        self.assertEqual(copied.links, src.links)


class TestClassLevelType(unittest.TestCase):
    """Until 0.2.0 each model carried its type as a class attribute, and
    callers compare `dso.type == Item.type` or map `{Item.type: Item}`."""

    def test_type_constants_on_the_classes(self):
        expected = {Item: "item", Community: "community", Collection: "collection",
                    Bundle: "bundle", Bitstream: "bitstream", Group: "group",
                    User: "user"}
        for cls, value in expected.items():
            with self.subTest(cls=cls.__name__):
                self.assertEqual(cls.type, value)
                self.assertEqual(cls({"uuid": "u"}).type, value)
        self.assertIsNone(DSpaceObject.type)

    def test_client_module_still_exposes_it(self):
        self.assertEqual(client_module.Item.type, "item")


if __name__ == "__main__":
    unittest.main()
