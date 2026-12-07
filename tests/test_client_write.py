"""
Write-path contract: the POST / DELETE methods this repo calls.

The sync tooling only ever inspects a handful of things off these calls
(``ResourcePolicy.id`` after a create, the response ``status_code`` after a
delete, ``Bitstream.uuid`` after an upload); the tests pin the request that is
sent *and* the object that comes back.
"""
import os
import tempfile
import unittest

import requests_mock

import _helpers  # noqa: F401
from _helpers import (
    make_client, sent_params, multipart_properties, bundle_json,
    bitstream_json, item_json, API, ITEM_UUID, COLLECTION_UUID,
    BITSTREAM_UUID, ANON_GROUP_UUID)
from dspace_rest_client.models import Item, Bundle, Bitstream


class TestCreateResourcePolicy(unittest.TestCase):

    def test_success_sends_params_body_and_returns_policy(self):
        c = make_client()
        with requests_mock.Mocker() as m:
            m.post(f"{API}/authz/resourcepolicies", status_code=201,
                   json={"id": 42, "action": "READ", "startDate": "2028-05-19",
                         "_embedded": {"group": {"name": "Anonymous",
                                                 "uuid": ANON_GROUP_UUID}}})
            rp = c.create_resourcepolicy(
                resource_uuid=BITSTREAM_UUID, group_uuid=ANON_GROUP_UUID,
                action="READ", start_date="2028-05-19")
            self.assertIsNotNone(rp)
            self.assertEqual(rp.id, 42)
            p = sent_params(m.last_request)
            self.assertEqual(p["resource"], [BITSTREAM_UUID])
            self.assertEqual(p["group"], [ANON_GROUP_UUID])
            body = m.last_request.json()
            self.assertEqual(body["action"], "READ")
            self.assertEqual(body["type"], "resourcepolicy")
            self.assertEqual(body["startDate"], "2028-05-19")

    def test_without_start_date_omits_it_from_body(self):
        c = make_client()
        with requests_mock.Mocker() as m:
            m.post(f"{API}/authz/resourcepolicies", status_code=201,
                   json={"id": 1, "action": "READ"})
            c.create_resourcepolicy(resource_uuid=BITSTREAM_UUID,
                                    group_uuid=ANON_GROUP_UUID)
            self.assertNotIn("startDate", m.last_request.json())

    def test_invalid_uuid_returns_none_without_request(self):
        c = make_client()
        with requests_mock.Mocker() as m:
            self.assertIsNone(c.create_resourcepolicy(
                resource_uuid="bad", group_uuid=ANON_GROUP_UUID))
            self.assertEqual(m.call_count, 0)

    def test_server_error_returns_none(self):
        c = make_client()
        with requests_mock.Mocker() as m:
            m.post(f"{API}/authz/resourcepolicies", status_code=500, text="boom")
            self.assertIsNone(c.create_resourcepolicy(
                resource_uuid=BITSTREAM_UUID, group_uuid=ANON_GROUP_UUID))


class TestApiDelete(unittest.TestCase):

    def test_returns_response_with_status_code(self):
        c = make_client()
        url = f"{API}/authz/resourcepolicies/42"
        with requests_mock.Mocker() as m:
            m.delete(url, status_code=204)
            self.assertEqual(c.api_delete(url, params=None).status_code, 204)

    def test_404_surfaces_as_response(self):
        # files_access treats a 404 on delete as "already gone" == success.
        c = make_client()
        url = f"{API}/authz/resourcepolicies/7"
        with requests_mock.Mocker() as m:
            m.delete(url, status_code=404)
            self.assertEqual(c.api_delete(url, params=None).status_code, 404)


class TestNonJsonForbiddenResponses(unittest.TestCase):

    def test_low_level_writes_return_non_json_403_without_crashing(self):
        c = make_client()
        url = f"{API}/forbidden"
        cases = (
            ("post", "POST", lambda: c.api_post(
                url, params=None, json={}, retry=True)),
            ("post_uri", "POST", lambda: c.api_post_uri(
                url, params=None, uri_list="http://example.test/resource", retry=True)),
            ("put", "PUT", lambda: c.api_put(
                url, params=None, json={}, retry=True)),
            ("put_uri", "PUT", lambda: c.api_put_uri(
                url, params=None, uri_list="http://example.test/resource", retry=True)),
            ("delete", "DELETE", lambda: c.api_delete(
                url, params=None, retry=True)),
            ("patch", "PATCH", lambda: c.api_patch(
                url, c.PatchOperation.REMOVE, "/metadata/dc.title", None,
                retry=True)),
        )
        for name, method, call in cases:
            with self.subTest(name=name), requests_mock.Mocker() as m:
                m.register_uri(method, url, status_code=403, text="Forbidden")
                self.assertEqual(call().status_code, 403)
                self.assertEqual(m.call_count, 1)


class TestMetadataPatches(unittest.TestCase):

    def test_invalid_add_and_remove_return_none(self):
        c = make_client()
        self.assertIsNone(c.add_metadata(None, "dc.title", "Title"))
        self.assertIsNone(c.remove_metadata(None, "dc.title"))


class TestCreateBundle(unittest.TestCase):

    def test_posts_to_item_bundles_and_returns_bundle(self):
        c = make_client()
        parent = Item(item_json(ITEM_UUID))
        with requests_mock.Mocker() as m:
            m.post(f"{API}/core/items/{ITEM_UUID}/bundles", status_code=201,
                   json=bundle_json("nb", "ORIGINAL"))
            b = c.create_bundle(parent=parent)
            self.assertIsInstance(b, Bundle)
            self.assertEqual(b.uuid, "nb")
            self.assertEqual(m.last_request.json(),
                             {"name": "ORIGINAL", "metadata": {}})

    def test_none_parent_returns_none(self):
        self.assertIsNone(make_client().create_bundle(parent=None))

    def test_server_error_returns_none(self):
        # a failed create returns None (not a uuid-less Bundle), so the
        # importer's `if not bundle` guard fires correctly.
        c = make_client()
        parent = Item(item_json(ITEM_UUID))
        with requests_mock.Mocker() as m:
            m.post(f"{API}/core/items/{ITEM_UUID}/bundles",
                   status_code=500, text="boom")
            self.assertIsNone(c.create_bundle(parent=parent))


class TestCreateItem(unittest.TestCase):

    def test_posts_with_owning_collection_param_and_returns_item(self):
        c = make_client()
        item = Item({"name": "New thesis", "metadata": {}})
        with requests_mock.Mocker() as m:
            m.post(f"{API}/core/items", status_code=201,
                   json=item_json("newu", "New thesis"))
            out = c.create_item(parent=COLLECTION_UUID, item=item)
            self.assertIsInstance(out, Item)
            self.assertEqual(out.uuid, "newu")
            self.assertEqual(sent_params(m.last_request)["owningCollection"],
                             [COLLECTION_UUID])
            # the POST body is item.as_dict() - this is how the importer's built
            # metadata actually reaches DSpace, so pin it, not just the uuid.
            body = m.last_request.json()
            self.assertEqual(body["name"], "New thesis")
            self.assertEqual(body["type"], "item")
            self.assertEqual(body["metadata"], {})
            self.assertIs(body["inArchive"], True)

    def test_server_error_returns_none(self):
        # a failed create returns None (not a uuid-less Item), so the importer's
        # `if dso is None` guard (reposync/_importer.py:127-129) fires correctly.
        c = make_client()
        item = Item({"name": "x", "metadata": {}})
        with requests_mock.Mocker() as m:
            m.post(f"{API}/core/items", status_code=500, text="boom")
            self.assertIsNone(c.create_item(parent=COLLECTION_UUID, item=item))

    def test_non_item_returns_none(self):
        self.assertIsNone(make_client().create_item(
            parent=COLLECTION_UUID, item={"not": "an item"}))

    def test_none_parent_returns_none(self):
        item = Item({"name": "x", "metadata": {}})
        self.assertIsNone(make_client().create_item(parent=None, item=item))


class TestCreateBitstream(unittest.TestCase):

    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".pdf")
        with os.fdopen(fd, "wb") as fh:
            fh.write(b"%PDF-1.4 hello world")
        self.addCleanup(lambda: os.path.exists(self.path) and os.unlink(self.path))

    def test_success_multipart_upload_returns_bitstream(self):
        c = make_client()
        bundle = Bundle(bundle_json("bnd"))
        with requests_mock.Mocker() as m:
            m.post(f"{API}/core/bundles/bnd/bitstreams", status_code=201,
                   json=bitstream_json("bsnew", "a.pdf", size=20))
            bs = c.create_bitstream(
                bundle=bundle, name="a.pdf", path=self.path,
                mime="application/pdf",
                metadata={"dc.title": [{"value": "a.pdf"}]})
            self.assertIsInstance(bs, Bitstream)
            self.assertEqual(bs.uuid, "bsnew")
            self.assertEqual(bs.sizeBytes, 20)
            # the request really was a multipart file upload...
            self.assertIn("multipart/form-data",
                          m.last_request.headers["Content-Type"])
            # ...carrying the name/bundleName/metadata that actually attach the
            # bitstream's metadata in DSpace (reposync/_utils.create_new_bitstream)
            props = multipart_properties(m.last_request)
            self.assertEqual(props["name"], "a.pdf")
            self.assertEqual(props["bundleName"], "ORIGINAL")  # == bundle.name
            self.assertEqual(props["metadata"], {"dc.title": [{"value": "a.pdf"}]})

    def test_server_error_returns_none(self):
        c = make_client()
        bundle = Bundle(bundle_json("bnd"))
        with requests_mock.Mocker() as m:
            m.post(f"{API}/core/bundles/bnd/bitstreams", status_code=500,
                   text="boom")
            self.assertIsNone(c.create_bitstream(
                bundle=bundle, name="a.pdf", path=self.path,
                mime="application/pdf"))

    def test_csrf_retry_preserves_custom_timeout(self):
        # the retry recursion used to drop a caller-supplied timeout override,
        # silently falling back to the client default on the retried request
        c = make_client()
        bundle = Bundle(bundle_json("bnd"))
        with requests_mock.Mocker() as m:
            m.post(f"{API}/core/bundles/bnd/bitstreams", [
                {"status_code": 403, "json": {"message": "CSRF token invalid"}},
                {"status_code": 201, "json": bitstream_json("bsnew", "a.pdf", size=20)},
            ])
            bs = c.create_bitstream(
                bundle=bundle, name="a.pdf", path=self.path,
                mime="application/pdf", timeout=900)
            self.assertIsInstance(bs, Bitstream)
            # initial attempt + exactly one CSRF retry, both bounded by the
            # caller's override rather than the client's flat default
            self.assertEqual(len(m.request_history), 2)
            self.assertEqual(m.request_history[0].timeout, 900)
            self.assertEqual(m.request_history[1].timeout, 900)

    def test_non_json_403_reauthenticates_and_retries(self):
        c = make_client()
        bundle = Bundle(bundle_json("bnd"))
        upload_url = f"{API}/core/bundles/bnd/bitstreams"
        with requests_mock.Mocker() as m:
            m.post(upload_url, [
                {"status_code": 403, "text": "Forbidden"},
                {"status_code": 201,
                 "json": bitstream_json("retried", "a.pdf", size=20)},
            ])
            m.post(f"{API}/authn/login", status_code=200,
                   headers={"Authorization": "Bearer refreshed"})
            m.get(f"{API}/authn/status", status_code=200,
                  json={"authenticated": True})

            bitstream = c.create_bitstream(
                bundle=bundle, name="a.pdf", path=self.path,
                mime="application/pdf")

            self.assertEqual(bitstream.uuid, "retried")
            upload_calls = [request for request in m.request_history
                            if request.url.split("?")[0] == upload_url]
            self.assertEqual(len(upload_calls), 2)
            # the retry must follow a real login and carry its new bearer
            # token - a retry that skipped authenticate() would pass the
            # checks above
            urls = [request.url.split("?")[0] for request in m.request_history]
            self.assertIn(f"{API}/authn/login", urls)
            self.assertLess(urls.index(f"{API}/authn/login"),
                            len(urls) - 1 - urls[::-1].index(upload_url))
            self.assertEqual(upload_calls[1].headers["Authorization"],
                             "Bearer refreshed")

    def test_xsrf_token_from_upload_response_updates_session(self):
        # create_bitstream must refresh the CSRF token through the one shared
        # update_token() path, exactly like every other write method.
        c = make_client()
        bundle = Bundle(bundle_json("bnd"))
        with requests_mock.Mocker() as m:
            m.post(f"{API}/core/bundles/bnd/bitstreams", status_code=201,
                   headers={"DSPACE-XSRF-TOKEN": "fresh-token"},
                   json=bitstream_json("bsnew", "a.pdf", size=20))
            c.create_bitstream(bundle=bundle, name="a.pdf", path=self.path,
                               mime="application/pdf")
            self.assertEqual(c.session.headers["X-XSRF-Token"], "fresh-token")
            self.assertEqual(c.session.cookies["X-XSRF-Token"], "fresh-token")


class TestCreateGroupAndUser(unittest.TestCase):

    def test_failed_create_returns_none(self):
        c = make_client()
        cases = (
            ("create_group", f"{API}/eperson/groups",
             lambda: c.create_group({"name": "G"})),
            ("create_user", f"{API}/eperson/epersons",
             lambda: c.create_user({"email": "a@dspace.test"})),
        )
        for name, url, call in cases:
            for status, kwargs in ((422, {"json": {"message": "Unprocessable"}}),
                                   (500, {"text": "<html>boom</html>"})):
                with self.subTest(name=name, status=status), \
                        requests_mock.Mocker() as m:
                    m.post(url, status_code=status, **kwargs)
                    self.assertIsNone(call())

    def test_created_returns_object_with_uuid(self):
        c = make_client()
        with requests_mock.Mocker() as m:
            m.post(f"{API}/eperson/groups", status_code=201,
                   json={"uuid": "g1", "name": "G", "type": "group"})
            m.post(f"{API}/eperson/epersons", status_code=201,
                   json={"uuid": "u1", "email": "a@dspace.test", "type": "eperson"})
            self.assertEqual(c.create_group({"name": "G"}).uuid, "g1")
            self.assertEqual(c.create_user({"email": "a@dspace.test"}).uuid, "u1")


class TestCreateClarinAllowances(unittest.TestCase):

    def test_requires_metadata_payload(self):
        # the previous hardcoded {"metadataValue":"Test"} is gone; with no
        # payload the call refuses and makes no request.
        c = make_client()
        with requests_mock.Mocker() as m:
            self.assertFalse(c.create_clarinlruallowances(BITSTREAM_UUID))
            self.assertEqual(m.call_count, 0)

    def test_posts_supplied_payload(self):
        c = make_client()
        payload = [{"metadataKey": "NAME", "metadataValue": "real value"}]
        with requests_mock.Mocker() as m:
            m.post(f"{API}/core/clarinusermetadata/manage", status_code=200,
                   json={})
            self.assertTrue(c.create_clarinlruallowances(BITSTREAM_UUID, payload))
            self.assertEqual(m.last_request.json(), payload)
            self.assertEqual(sent_params(m.last_request)["bitstreamUUID"],
                             [BITSTREAM_UUID])


if __name__ == "__main__":
    unittest.main()
