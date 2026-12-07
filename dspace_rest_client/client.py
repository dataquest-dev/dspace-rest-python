# This software is licenced under the BSD 3-Clause licence
# available at https://opensource.org/licenses/BSD-3-Clause
# and described in the LICENSE.txt file in the root of this project

"""
DSpace REST API client library. Intended to make interacting with DSpace in Python 3 easier, particularly
when creating, updating, retrieving and deleting DSpace Objects.
This client library is a work in progress and currently only implements the most basic functionality.
It was originally created to assist with a migration of container structure, items and bitstreams from a non-DSpace
system to a new DSpace 7 repository.

It needs a lot of expansion: resource policies and permissions, validation of prepared objects and responses,
better abstracting and handling of HAL-like API responses, plus just all the other endpoints and operations implemented.

@author Kim Shepherd <kim@shepherd.nz>
"""
from __future__ import annotations

from json import dumps
import logging
import threading
import os
from typing import Any, Optional, Tuple, Union
from urllib.parse import urlparse
from uuid import UUID

import requests
from requests import Request

from .models import (
    Bitstream,
    Bundle,
    Collection,
    Community,
    DSpaceObject,
    ExternalDataObject,
    Group,
    HALResource,
    Item,
    ResourcePolicy,
    SimpleDSpaceObject,
    User,
)

# the models are re-exported: `from .models import *` used to make them
# importable from here, and callers rely on it
__all__ = ['DSpaceClient', 'Bitstream', 'Bundle', 'Collection', 'Community',
           'DSpaceObject', 'ExternalDataObject', 'Group', 'HALResource', 'Item',
           'ResourcePolicy', 'SimpleDSpaceObject', 'User']

# default of DSpaceClient(proxies=...): use PROXY_DICT; distinct from None
_PROXY_DICT_DEFAULT: Any = object()

# cap on the response body echoed into an error log line
_ERR_BODY_MAX = 500

_logger = logging.getLogger("dspace.client")
# A library must not configure the root logger - that is the consuming
# application's job. Attach a NullHandler (once) so records are dropped unless
# the application opts in to logging - guarded so reloads/re-imports don't
# accumulate duplicate handlers.
if not any(isinstance(h, logging.NullHandler) for h in _logger.handlers):
    _logger.addHandler(logging.NullHandler())


def _has_uuid(resource: Any) -> bool:
    """A created resource has a uuid; an error body (or no body) does not."""
    return isinstance(resource, dict) and bool(resource.get('uuid'))


def parse_json(response) -> Any:
    """
    Simple static method to handle ValueError if JSON is invalid in response body
    @param response: the http response object (which should contain JSON)
    @return: parsed JSON object
    """
    response_json = None
    try:
        if response is not None:
            response_json = response.json()
    except ValueError as err:
        if response is not None:
            _logger.error(
                f'Error parsing response JSON: {err}. Body text: {response.text}')
        else:
            _logger.error(f'Error parsing response JSON: {err}. Response is None')
    return response_json


def _is_valid_uuid(value: object) -> bool:
    """Return True if `value` is a uuid.UUID or a well-formed UUID string, else False."""
    if isinstance(value, UUID):
        return True
    if not isinstance(value, str):
        return False
    try:
        UUID(value)
        return True
    except ValueError:
        return False


def _is_csrf_failure(response: requests.Response) -> bool:
    """A 403 that a retry with a fresh XSRF token can fix: DSpace either says so in
    a JSON message or sends the replacement token in the DSPACE-XSRF-TOKEN header."""
    return ('DSPACE-XSRF-TOKEN' in response.headers
            or _response_message_contains(response, 'CSRF token'))


def _response_message_contains(response: requests.Response, text: str) -> bool:
    response_json = parse_json(response)
    if not isinstance(response_json, dict):
        return False
    return text in str(response_json.get('message', ''))


class DSpaceClient:
    """
    Main class of the API client itself. This client uses request sessions to connect and authenticate to
    the REST API, maintain XSRF tokens, and all GET, POST, PUT, PATCH operations.
    Low-level api_get, api_post, api_put, api_delete, api_patch functions are defined to handle the requests and do
    retries / XSRF refreshes where necessary.
    Higher level get, create, update, partial_update (patch) functions are implemented for each DSO type
    """
    # Set up basic environment, variables
    session: requests.Session
    API_ENDPOINT = 'http://localhost:8080/server/api'
    SOLR_ENDPOINT = 'http://localhost:8983/solr'
    SOLR_AUTH = None
    USER_AGENT = 'DSpace Python REST Client'
    if 'DSPACE_API_ENDPOINT' in os.environ:
        API_ENDPOINT = os.environ['DSPACE_API_ENDPOINT']
    LOGIN_URL = f'{API_ENDPOINT}/authn/login'
    USERNAME = 'username@test.system.edu'
    if 'DSPACE_API_USERNAME' in os.environ:
        USERNAME = os.environ['DSPACE_API_USERNAME']
    PASSWORD = 'password'
    if 'DSPACE_API_PASSWORD' in os.environ:
        PASSWORD = os.environ['DSPACE_API_PASSWORD']
    if 'SOLR_ENDPOINT' in os.environ:
        SOLR_ENDPOINT = os.environ['SOLR_ENDPOINT']
    if 'SOLR_AUTH' in os.environ:
        SOLR_AUTH = os.environ['SOLR_AUTH']
    if 'USER_AGENT' in os.environ:
        USER_AGENT = os.environ['USER_AGENT']
    verbose = False
    ITER_PAGE_SIZE = 20
    # Default per-request timeout in seconds so a stalled server cannot hang the
    # client forever; override via the `timeout` constructor argument.
    DEFAULT_TIMEOUT = 60
    PROXY_DICT = (
        {"http": os.environ["PROXY_URL"], "https": os.environ["PROXY_URL"]}
        if "PROXY_URL" in os.environ else {}
    )

    # Simple enum for patch operation types
    class PatchOperation:
        ADD = 'add'
        REMOVE = 'remove'
        REPLACE = 'replace'
        MOVE = 'move'

    def __init__(self, api_endpoint: str = API_ENDPOINT, username: str = USERNAME,
                 password: str = PASSWORD, solr_endpoint: str = SOLR_ENDPOINT,
                 solr_auth=SOLR_AUTH, fake_user_agent: bool = False,
                 proxies: Any = _PROXY_DICT_DEFAULT,
                 timeout: Optional[Union[float, Tuple[float, float]]] = None) -> None:
        """
        Accept optional API endpoint, username, password arguments using the OS environment variables as defaults
        :param api_endpoint:    base path to DSpace REST API, eg. http://localhost:8080/server/api
        :param username:        username with appropriate privileges to perform operations on REST API
        :param password:        password for the above username
        :param timeout:         default per-request timeout in seconds, used by every request unless a
                                method call overrides it (eg. create_bitstream's own timeout argument).
                                None (default) falls back to DEFAULT_TIMEOUT (60s).
        """
        self.session = requests.Session()
        self.API_ENDPOINT = api_endpoint
        self.LOGIN_URL = f'{self.API_ENDPOINT}/authn/login'
        self.USERNAME = username
        self.PASSWORD = password
        self.SOLR_ENDPOINT = solr_endpoint
        # Copy the class-level default so per-instance mutation of `proxies`
        # never leaks into other default-constructed clients. An explicit None
        # is kept: requests then resolves proxies itself.
        self.proxies = (dict(self.PROXY_DICT) if proxies is _PROXY_DICT_DEFAULT
                        else proxies)
        self.solr = None
        self._tls = threading.local()
        self._last_err = None
        self.timeout = timeout if timeout is not None else self.DEFAULT_TIMEOUT
        try:
            import pysolr
        except ImportError:
            pysolr = None
        if pysolr is not None:
            try:
                self.solr = pysolr.Solr(
                    url=solr_endpoint, always_commit=True, timeout=300, auth=solr_auth)
            except Exception as e:  # pylint: disable=broad-exception-caught
                # REST calls must keep working; only solr_query() needs Solr
                _logger.warning(f'Solr client not initialised, solr_query() unavailable: {e}')
        # If fake_user_agent was specified, use this string that is known (as of 2023-12-03) to succeed with
        # requests to Cloudfront-protected API endpoints (tested on demo.dspace.org)
        # Otherwise, the user agent will be the more helpful and accurate default of 'DSpace Python REST Client'
        # To override the user agent to your own string, instead set the USER_AGENT environment variable first
        # eg `export USER_AGENT="My Custom Agent String / 1.0`, and don't specify a value for fake_user_agent
        if fake_user_agent:
            self.USER_AGENT = 'Mozilla/5.0 (Windows NT 6.2; WOW64) AppleWebKit/537.36 (KHTML, like Gecko) ' \
                              'Chrome/39.0.2171.95 Safari/537.36'
        # Set headers based on this
        self.auth_request_headers = {'User-Agent': self.USER_AGENT}
        self.request_headers = {
            'Content-type': 'application/json', 'User-Agent': self.USER_AGENT}
        self.list_request_headers = {
            'Content-type': 'text/uri-list', 'User-Agent': self.USER_AGENT}

    @property
    def _last_err(self) -> Optional[requests.Response]:
        # per thread: a client shared by worker threads must not hand one
        # thread's failed response to another thread's caller
        return getattr(self._tls, 'last_err', None)

    @_last_err.setter
    def _last_err(self, value: Optional[requests.Response]) -> None:
        self._tls.last_err = value

    @property
    def last_err(self) -> Optional[requests.Response]:
        return self._last_err

    def authenticate(self, retry: bool = False) -> bool:
        """
        Authenticate with the DSpace REST API. As with other operations, perform XSRF refreshes when necessary.
        After POST, check /authn/status and log success if the authenticated json property is true
        @return: response object
        """
        # Set headers for requests made during authentication
        # Get and update CSRF token
        r = self.session.post(self.LOGIN_URL, data={'user': self.USERNAME, 'password': self.PASSWORD},
                              headers=self.auth_request_headers,
                              proxies=self.proxies, timeout=self.timeout)
        self.update_token(r)

        if r.status_code == 403:
            # 403 Forbidden
            # If we had a CSRF failure, retry the request with the updated token
            # After speaking in #dev it seems that these do need occasional refreshes but I suspect
            # it's happening too often for me, so check for accidentally triggering it
            if retry:
                _logger.error(
                    f'Too many retries updating token: {r.status_code}: {r.text}')
                return False
            _logger.debug("Retrying request with updated CSRF token")
            return self.authenticate(retry=True)

        if r.status_code == 401:
            # 401 Unauthorized
            # If we get a 401, this means a general authentication failure
            _logger.error(
                f'Authentication failure: invalid credentials for user {self.USERNAME}')
            return False

        # Update headers with new bearer token if present
        if 'Authorization' in r.headers:
            self.session.headers.update({'Authorization': r.headers['Authorization']})

        # Get and check authentication status
        r = self.session.get(f'{self.API_ENDPOINT}/authn/status', headers=self.request_headers,
                             proxies=self.proxies, timeout=self.timeout)
        if r.status_code == 200:
            r_json = parse_json(r)
            if 'authenticated' in r_json and r_json['authenticated'] is True:
                _logger.info(f'Authenticated successfully as {self.USERNAME}')
                return r_json['authenticated']

        # Default, return false
        return False

    def verify_response(self, r, id_str: str, as_json: bool = False) -> bool:
        """
            Verify response from API. If response is not 200, log error and return False.
        """
        if r.status_code != 200:
            _logger.error(
                f'Error response [{id_str}]: {r.status_code}: {r.text} ... [ {r.url} ]')
            self._last_err = r
            return False

        if as_json:
            try:
                r.json()
            except ValueError:
                _logger.error(
                    f'Error parsing JSON response [{id_str}]: {r.text} ... [ {r.url} ]')
                return False

        return True

    def refresh_token(self) -> None:
        """
        If the DSPACE-XSRF-TOKEN appears, we need to update our local stored token and re-send our API request
        @return: None
        """
        r = self.api_post(self.LOGIN_URL, None, None)
        self.update_token(r)

    def api_get(self, url: str, params=None, data=None,
                headers=None) -> requests.Response:
        """
        Perform a GET request. Refresh XSRF token if necessary.
        @param url:     DSpace REST API URL
        @param params:  any parameters to include (eg ?page=0)
        @param data:    any data to supply (typically not relevant for GET)
        @param headers: any override headers (eg. with short-lived token for download)
        @return:        Response from API
        """
        self._last_err = None
        if headers is None:
            headers = self.request_headers
        r = self.session.get(url, params=params, data=data, headers=headers,
                             proxies=self.proxies, timeout=self.timeout)
        self.update_token(r)
        return r

    def api_post(self, url: str, params, json: Any, retry: bool = False,
                 timeout=None) -> requests.Response:
        """
        Perform a POST request. Refresh XSRF token if necessary.
        POSTs are typically used to create objects.
        @param url:     DSpace REST API URL
        @param params:  Any parameters to include (eg ?parent=abbc-....)
        @param json:    Data in json-ready form (dict) to send as POST body (eg. item.as_dict())
        @param retry:   Has this method already been retried? Used if we need to refresh XSRF.
        @return:        Response from API
        """
        self._last_err = None
        r = self.session.post(url, json=json, params=params, headers=self.request_headers,
                              proxies=self.proxies, timeout=timeout if timeout is not None else self.timeout)
        self.update_token(r)

        if r.status_code == 403:
            # 403 Forbidden
            # If we had a CSRF failure, retry the request with the updated token
            # After speaking in #dev it seems that these do need occasional refreshes but I suspect
            # it's happening too often for me, so check for accidentally triggering it
            if _is_csrf_failure(r):
                if retry:
                    _logger.warning(
                        f'Too many retries updating token: {r.status_code}: {r.text}')
                else:
                    _logger.debug("Retrying request with updated CSRF token")
                    return self.api_post(url, params=params, json=json, retry=True, timeout=timeout)

        # we need to log in again, if there is login error. This is a bad
        # solution copied from the past
        elif r.status_code == 401:
            if _response_message_contains(r, 'Authentication is required'):
                if retry:
                    _logger.error(
                        'API Post: Already retried... something must be wrong')
                else:
                    _logger.debug("API Post: Retrying request with updated CSRF token")
                    # try to authenticate
                    self.authenticate()
                    # Try to authenticate and repeat the request 3 times -
                    # if it won't happen log error
                    return self.api_post(url, params=params, json=json, retry=True, timeout=timeout)
        return r

    def api_post_uri(self, url: str, params, uri_list,
                     retry: bool = False) -> requests.Response:
        """
        Perform a POST request. Refresh XSRF token if necessary.
        POSTs are typically used to create objects.
        @param url:     DSpace REST API URL
        @param params:  Any parameters to include (eg ?parent=abbc-....)
        @param uri_list: One or more URIs referencing objects
        @param retry:   Has this method already been retried? Used if we need to refresh XSRF.
        @return:        Response from API
        """
        self._last_err = None
        r = self.session.post(url, data=uri_list, params=params, headers=self.list_request_headers,
                              proxies=self.proxies, timeout=self.timeout)
        self.update_token(r)

        if r.status_code == 403:
            # 403 Forbidden
            # If we had a CSRF failure, retry the request with the updated token
            # After speaking in #dev it seems that these do need occasional refreshes but I suspect
            # it's happening too often for me, so check for accidentally triggering it
            if _is_csrf_failure(r):
                if retry:
                    _logger.warning(
                        f'Too many retries updating token: {r.status_code}: {r.text}')
                else:
                    _logger.debug("Retrying request with updated CSRF token")
                    return self.api_post_uri(url, params=params, uri_list=uri_list, retry=True)

        return r

    def api_put(self, url: str, params, json: Any,
                retry: bool = False) -> requests.Response:
        """
        Perform a PUT request. Refresh XSRF token if necessary.
        PUTs are typically used to update objects.
        @param url:     DSpace REST API URL
        @param params:  Any parameters to include (eg ?parent=abbc-....)
        @param json:    Data in json-ready form (dict) to send as PUT body (eg. item.as_dict())
        @param retry:   Has this method already been retried? Used if we need to refresh XSRF.
        @return:        Response from API
        """
        self._last_err = None
        r = self.session.put(url, params=params, json=json, headers=self.request_headers,
                             proxies=self.proxies, timeout=self.timeout)
        self.update_token(r)

        if r.status_code == 403:
            # 403 Forbidden
            # If we had a CSRF failure, retry the request with the updated token
            # After speaking in #dev it seems that these do need occasional refreshes but I suspect
            # it's happening too often for me, so check for accidentally triggering it
            _logger.debug(r.text)
            # Parse response
            if _is_csrf_failure(r):
                if retry:
                    _logger.warning(
                        f'Too many retries updating token: {r.status_code}: {r.text}')
                else:
                    _logger.debug("Retrying request with updated CSRF token")
                    return self.api_put(url, params=params, json=json, retry=True)

        return r

    def api_put_uri(self, url: str, params, uri_list,
                    retry: bool = False) -> requests.Response:
        """
        Perform a PUT request. Refresh XSRF token if necessary.
        PUTs are typically used to update objects.
        @param url:     DSpace REST API URL
        @param params:  Any parameters to include (eg ?parent=abbc-....)
        @param uri_list: One or more URIs referencing objects
        @param retry:   Has this method already been retried? Used if we need to refresh XSRF.
        @return:        Response from API
        """
        self._last_err = None
        r = self.session.put(url, params=params, data=uri_list, headers=self.list_request_headers,
                             proxies=self.proxies, timeout=self.timeout)
        self.update_token(r)

        if r.status_code == 403:
            # 403 Forbidden
            # If we had a CSRF failure, retry the request with the updated token
            # After speaking in #dev it seems that these do need occasional refreshes but I suspect
            # it's happening too often for me, so check for accidentally triggering it
            _logger.debug(r.text)
            # Parse response
            if _is_csrf_failure(r):
                if retry:
                    _logger.warning(
                        f'Too many retries updating token: {r.status_code}: {r.text}')
                else:
                    _logger.debug("Retrying request with updated CSRF token")
                    return self.api_put_uri(url, params=params, uri_list=uri_list, retry=True)

        return r

    def api_delete(self, url: str, params, retry: bool = False) -> requests.Response:
        """
        Perform a DELETE request. Refresh XSRF token if necessary.
        DELETES are typically used to update objects.
        @param url:     DSpace REST API URL
        @param params:  Any parameters to include (eg ?parent=abbc-....)
        @param retry:   Has this method already been retried? Used if we need to refresh XSRF.
        @return:        Response from API
        """
        self._last_err = None
        r = self.session.delete(url, params=params, headers=self.request_headers,
                                proxies=self.proxies, timeout=self.timeout)
        self.update_token(r)

        if r.status_code == 403:
            # 403 Forbidden
            # If we had a CSRF failure, retry the request with the updated token
            # After speaking in #dev it seems that these do need occasional refreshes but I suspect
            # it's happening too often for me, so check for accidentally triggering it
            _logger.debug(r.text)
            # Parse response
            if _is_csrf_failure(r):
                if retry:
                    _logger.warning(
                        f'Too many retries updating token: {r.status_code}: {r.text}')
                else:
                    _logger.debug("Retrying request with updated CSRF token")
                    return self.api_delete(url, params=params, retry=True)

        return r

    def api_patch(self, url: str, operation, path, value, params=None,
                  retry: bool = False) -> Optional[requests.Response]:
        """
        @param url: DSpace REST API URL
        @param operation: 'add', 'remove', 'replace', or 'move' (see PatchOperation enumeration)
        @param path: path to perform operation - eg, metadata, withdrawn, etc.
        @param value: new value for add or replace operations, or 'original' path for move operations
        @param params:  Optional parameters
        @param retry:   Has this method already been retried? Used if we need to refresh XSRF.
        @return:
        @see https://github.com/DSpace/RestContract/blob/main/metadata-patch.md
        """
        self._last_err = None
        if url is None:
            _logger.error('Missing required URL argument')
            return None
        if path is None:
            _logger.error(
                'Need valid path eg. /withdrawn or /metadata/dc.title/0/language')
            return None
        if operation in (self.PatchOperation.ADD, self.PatchOperation.REPLACE,
                         self.PatchOperation.MOVE) and value is None:
            # missing value required for add/replace/move operations
            _logger.error(
                'Missing required "value" argument for add/replace/move operations')
            return None

        # compile patch data
        data = {
            "op": operation,
            "path": path
        }
        if value is not None:
            if operation == self.PatchOperation.MOVE:
                data["from"] = value
            else:
                data["value"] = value

        # set headers
        # perform patch request
        r = self.session.patch(url, json=[data], params=params, headers=self.request_headers,
                               proxies=self.proxies, timeout=self.timeout)
        self.update_token(r)

        if r.status_code == 403:
            # 403 Forbidden
            # If we had a CSRF failure, retry the request with the updated token
            # After speaking in #dev it seems that these do need occasional refreshes but I suspect
            # it's happening too often for me, so check for accidentally triggering it
            _logger.debug(r.text)
            if _is_csrf_failure(r):
                if retry:
                    _logger.warning(
                        f'Too many retries updating token: {r.status_code}: {r.text}')
                else:
                    _logger.debug("Retrying request with updated CSRF token")
                    return self.api_patch(url, operation, path, value, params, True)
        elif r.status_code == 200:
            # 200 Success
            _logger.info(
                f'successful patch update to {r.json()["type"]} {r.json()["id"]}')

        # Return the raw API response
        return r

    # PAGINATION
    def search_objects(self, query=None, scope=None, filters=None, page: Optional[int] = 0,
                       size: Optional[int] = 20, sort=None, dso_type=None, details=None) -> list:
        """
        Do a basic search with optional query, filters and dsoType params.
        @param query:   query string
        @param scope:   uuid to limit search scope, eg. owning collection, parent community, etc.
        @param filters: discovery filters as dict eg. {'f.entityType': 'Publication,equals', ... }
        @param page: page number (not like 'start' as this is not row number, but page number of size {size})
        @param size: size of page (aka. 'rows'), affects the page parameter above
        @param sort: sort eg. 'title,asc'
        @param dso_type: DSO type to further filter results
        @return:        list of DspaceObject objects constructed from API resources
        """
        dsos = []
        if filters is None:
            filters = {}
        url = f'{self.API_ENDPOINT}/discover/search/objects'
        # we will add params to filters, so
        params = {}
        if query is not None:
            params['query'] = query
        if scope is not None:
            params['scope'] = scope
        if dso_type is not None:
            params['dsoType'] = dso_type
        if size is not None:
            params['size'] = size
        if page is not None:
            params['page'] = page
        if sort is not None:
            params['sort'] = sort

        r_json = self.fetch_resource(url=url, params={**params, **filters})

        # instead lots of 'does this key exist, etc etc' checks, just go for it and wrap in a try?
        try:
            if details is not None:
                details["page"] = r_json['_embedded']['searchResult']['page']
            results = r_json['_embedded']['searchResult']['_embedded']['objects']
            for result in results:
                resource = result['_embedded']['indexableObject']
                dso = DSpaceObject(resource)
                dsos.append(dso)
        except (TypeError, ValueError) as err:
            _logger.error(f'error parsing search result json {err}')

        return dsos

    def fetch_resource(self, url: str, params=None) -> Any:
        """
        Simple function for higher-level 'get' functions to use whenever they want
        to retrieve JSON resources from the API
        @param url:     DSpace REST API URL
        @param params:  Optional params
        @return:        JSON parsed from API response or None if error
        """
        r = self.api_get(url, params, None)
        if r.status_code != 200:
            # record the failing response so callers can tell a 404 (the
            # resource is gone) from a transient 5xx before we drop the body
            self._last_err = r
            # keep the query: on search endpoints it holds the only resource id
            u = urlparse(r.url)
            path = f'{u.path}?{u.query}' if u.query else u.path
            if r.status_code == 401:
                _logger.warning(
                    f'DSpace returned 401 for [{path}] - authentication required '
                    '(session expired or not logged in)')
            elif r.status_code == 404:
                _logger.warning(
                    f'DSpace returned 404 for [{path}] - resource not found (deleted?)')
            else:
                _logger.error(
                    f'Error encountered fetching resource: {r.status_code} for '
                    f'[{path}]: {r.text[:_ERR_BODY_MAX]}')
            return None
        # ValueError / JSON handling moved to static method
        return parse_json(r)

    def _fetch_all_pages(self, url, params, key, what):
        """
        Fetch a HAL list with every page from params['page'] (default 0) on, and
        verify the collected count against the server's page.totalElements.
        @param url:     DSpace REST API URL
        @param params:  query params of the first request, reused for later pages
        @param key:     name of the list under '_embedded', eg. 'bundles'
        @param what:    noun for error messages, eg. 'bundles'
        @return:        list of raw JSON resources, or None when the FIRST request
                        failed (self._last_err holds it; the caller decides)
        @raise RuntimeError: a later page failed, or fewer/more elements arrived
                        than the server reported - never a silently partial list
        """
        r_json = self.fetch_resource(url, params=params)
        if r_json is None:
            return None
        resources = list((r_json.get('_embedded') or {}).get(key) or [])
        page = r_json.get('page')
        if page is None:
            return resources
        first = page.get('number', 0)
        # bounded by the first response, so a server repeating a page cannot loop
        for number in range(first + 1, page.get('totalPages', 0)):
            r_json = self.fetch_resource(url, params={**params, 'page': number})
            if r_json is None:
                status = getattr(self._last_err, 'status_code', None)
                raise RuntimeError(
                    f'Failed to fetch {what} page {number}: HTTP {status} [{url}]')
            # a server ignoring `page` repeats an earlier page: the count could
            # still match totalElements while the real page is missing
            got = (r_json.get('page') or {}).get('number')
            if got is not None and got != number:
                raise RuntimeError(
                    f'Inconsistent {what}: asked for page {number}, got page {got} '
                    f'[{url}]')
            resources.extend((r_json.get('_embedded') or {}).get(key) or [])
        total = page.get('totalElements')
        if total is None:
            return resources
        expected = max(total - first * page.get('size', 0), 0)
        if len(resources) != expected:
            raise RuntimeError(
                f'Incomplete {what}: collected {len(resources)} of {expected} '
                f'[{url}]')
        return resources

    def _raise_unless_single_404(self, what: str, url: str, single: bool) -> None:
        """
        After a failed fetch_resource: return for a single-object lookup that
        404s (the caller returns None), raise RuntimeError (HTTP status + url)
        for anything else - a paging caller reads an empty or None page as the
        end of the list.
        """
        status = getattr(self._last_err, 'status_code', None)
        if single and status == 404:
            return
        reason = f'HTTP {status}' if status is not None else 'invalid or non-JSON response'
        raise RuntimeError(f'Failed to fetch {what}: {reason} [{url}]')

    def get_resourcepolicy(self, uuid: str,
                           action: Optional[str] = 'READ') -> Optional[list]:
        """
        Fetch resource policies for a given resource UUID and action.
        @param uuid:    resource UUID to search for
        @param action:  action name to filter by (default: READ)
        @return:        Parsed JSON response from fetch_resource or None if error
        """
        if not _is_valid_uuid(uuid):
            _logger.error(f'Invalid resource UUID: {uuid}')
            return None
        url = f'{self.API_ENDPOINT}/authz/resourcepolicies/search/resource'
        params = {'uuid': uuid}
        if action is not None:
            params['action'] = action
        arr = self._fetch_all_pages(url, params, 'resourcepolicies',
                                    'resource policies')
        if arr is None:
            return None
        if not arr:
            _logger.debug(f"No resource policies found for resource UUID: {uuid} [{url}]")
        return [ResourcePolicy(x) for x in arr]

    def create_resourcepolicy(
            self, resource_uuid: str, group_uuid: str, action: str = 'READ',
            start_date=None, end_date=None,
    ) -> Optional[ResourcePolicy]:
        """
        Create a new resource policy for a given DSpace resource.
        Uses POST /api/authz/resourcepolicies?resource=<uuid>&group=<uuid>
        @param resource_uuid:   UUID of the target bitstream (or other resource)
        @param group_uuid:      UUID of the group to grant access to
        @param action:          action name (default: READ)
        @param start_date:      optional start date string (ISO 8601, YYYY-MM-DD)
        @param end_date:        optional end date string (ISO 8601, YYYY-MM-DD)
        @return:                ResourcePolicy on success, None on failure
        """
        if not _is_valid_uuid(resource_uuid) or not _is_valid_uuid(group_uuid):
            _logger.error(f'Invalid UUID: resource={resource_uuid}, group={group_uuid}')
            return None

        url = f'{self.API_ENDPOINT}/authz/resourcepolicies'
        params = {
            'resource': resource_uuid,
            'group': group_uuid,
        }
        data = {
            'action': action,
            'type': 'resourcepolicy',
        }
        if start_date is not None:
            data['startDate'] = start_date
        if end_date is not None:
            data['endDate'] = end_date

        r = self.api_post(url, params=params, json=data)
        if r.status_code in (200, 201):
            rp = ResourcePolicy(parse_json(r))
            _logger.info(
                f'Created resource policy id={rp.id} for resource {resource_uuid}')
            return rp

        _logger.error(
            f'Failed to create resource policy: {r.status_code}: {r.text}')
        return None

    def get_dso(self, url: str, uuid: str) -> Optional[requests.Response]:
        """
        Base 'get DSpace Object' function.
        Uses fetch_resource which itself calls parse_json on the raw response before returning.
        @param url:     DSpace REST API URL
        @param uuid:    UUID of object to retrieve
        @return:        Parsed JSON response from fetch_resource
        """
        if not _is_valid_uuid(uuid):
            _logger.error(f'Invalid DSO UUID: {uuid}')
            return None
        url = f'{url}/{uuid}'
        return self.api_get(url, None, None)

    def create_dso(self, url: str, params, data) -> requests.Response:
        """
        Base 'create DSpace Object' function.
        Takes JSON data and some POST parameters and returns the response.
        @param url:     DSpace REST API URL
        @param params:  Any parameters to pass in the request, eg. parentCollection for a new item
        @param data:    JSON data expected by the REST API to create the new resource
        @return:        Raw API response. New DSO *could* be returned but for error checking purposes, raw response
                        is nice too and can always be parsed from this response later.
        """
        r = self.api_post(url, params, data)
        if r.status_code == 201:
            # 201 Created - success!
            new_dso = parse_json(r)
            if isinstance(new_dso, dict):
                _logger.info(
                    f'Object type[{new_dso.get("type")}] uuid:[{new_dso.get("uuid")}] '
                    'created successfully!')
            else:
                _logger.error(f'create returned 201 without a JSON object body ({url})')
        else:
            _logger.error(f'create operation failed: {r.status_code}: {r.text} ({url})')
        return r

    def update_dso(self, dso, params=None) -> Optional[DSpaceObject]:
        """
        Update DSpaceObject. Takes a DSpaceObject and any optional parameters. Will send a PUT update to the remote
        object and return the updated object, typed correctly.
        :param dso:     DSpaceObject with locally updated data, to send in PUT request
        :param params:  Optional parameters
        :return:

        """
        if dso is None:
            return None
        dso_type = type(dso)
        if not isinstance(dso, SimpleDSpaceObject):
            _logger.error('Only SimpleDSpaceObject types (eg Item, Collection, Community) '
                          'are supported by generic update_dso PUT.')
            return dso
        try:
            # Get self URI from HAL links
            url = dso.links['self']['href']
            # Get and clean data - there are some unalterable fields that could cause errors
            data = dso.as_dict()

            if 'lastModified' in data:
                data.pop('lastModified')
            r = self.api_put(url, params=params, json=data)
            if r.status_code == 200:
                # 200 OK - success!
                updated_dso = dso_type(parse_json(r))
                _logger.debug(
                    f'{updated_dso.type} {updated_dso.uuid} updated successfully!')
                return updated_dso
            _logger.error(f'update operation failed: {r.status_code}: {r.text} ({url})')
            return None

        except ValueError:
            _logger.error("Error parsing DSO response", exc_info=True)
            return None

    def delete_dso(self, dso=None, url=None, params=None):
        """
        Delete DSpaceObject. Takes a DSpaceObject and any optional parameters. Will send a PUT update to the remote
        object and return the updated object, typed correctly.
        :param dso:     DSpaceObject from which to parse self link
        :param params:  Optional parameters
        :param url:     URI if not deleting from DSO
        :return:

        """
        if dso is None:
            if url is None:
                _logger.error('Need a DSO or a URL to delete')
                return None
        else:
            if not isinstance(dso, SimpleDSpaceObject):
                _logger.error('Only SimpleDSpaceObject types (eg Item, Collection, Community, EPerson) '
                              'are supported by generic update_dso PUT.')
                return dso
            # Get self URI from HAL links
            url = dso.links['self']['href']

        try:
            r = self.api_delete(url, params=params)
            if r.status_code == 204:
                # 204 No Content - success!
                _logger.info(f'{url} was deleted successfully!')
                return r
            _logger.error(f'update operation failed: {r.status_code}: {r.text} ({url})')
            return None
        except ValueError as e:
            _logger.error(f'Error deleting DSO {dso.uuid}: {e}')
            return None

    # PAGINATION
    def get_bundles(self, parent=None, uuid=None, page: Optional[int] = 0, size: Optional[int] = 20,
                    sort=None) -> list:
        """
        Get bundles for an item
        @param parent:  python Item object, from which the UUID will be referenced in the URL.
                        This is mutually exclusive to the 'uuid' argument, returning all bundles for the item.
        @param uuid:    Bundle UUID. This is mutually exclusive to the 'parent' argument, returning just this bundle
        @return:        List of bundles (single UUID bundle result is wrapped in a list before returning)
        """
        # TODO: It is probably wise to allow the parent UUID to be simply passed as an alternative to having the full
        #  python object as constructed by this REST client, for more flexible usage.
        bundles: list[Bundle] = []
        single_result = False
        if uuid is not None:
            url = f'{self.API_ENDPOINT}/core/bundles/{uuid}'
            single_result = True
        elif parent is not None:
            url = f'{self.API_ENDPOINT}/core/items/{parent.uuid}/bundles'
        else:
            return []
        params: dict[str, Any] = {}
        if size is not None:
            params['size'] = size
        if page is not None:
            params['page'] = page
        if sort is not None:
            params['sort'] = sort
        if single_result:
            result = self.fetch_resource(url, params=params)
        else:
            result = self._fetch_all_pages(url, params, 'bundles', 'bundles')
        if result is None:
            status = getattr(self._last_err, 'status_code', None)
            if status == 404:
                # a deleted item (or bundle) simply has no bundles, which is a
                # clean empty result, not a crash.
                _logger.info(f'No bundles: resource not found (404) [{url}]')
                return bundles
            # any other failure surfaces with its status + url, not as an opaque
            # 'NoneType is not subscriptable' further down, so the caller can
            # see what failed and retry.
            raise RuntimeError(f'Failed to fetch bundles: HTTP {status} [{url}]')
        try:
            if single_result:
                bundles.append(Bundle(result))
            if not single_result:
                for resource in result:
                    bundles.append(Bundle(resource))
        except ValueError as err:
            _logger.error(f'error parsing bundle results: {err}')

        return bundles

    def create_bundle(self, parent=None, name: str = 'ORIGINAL') -> Optional[Bundle]:
        """
        Create new bundle in the specified item
        @param parent:  Parent python Item, the UUID of which will be used in the URL path
        @param name:    Name of the bundle. Default: ORIGINAL
        @return:        constructed python Bundle object from the response JSON
                        (note: this is a bit inconsistent with create_dso usage where the raw response is returned)
        """
        # TODO: It is probably wise to allow the parent UUID to be simply passed as an alternative to having the full
        #  python object as constructed by this REST client, for more flexible usage.
        if parent is None:
            return None
        url = f'{self.API_ENDPOINT}/core/items/{parent.uuid}/bundles'
        r = self.api_post(url, params=None, json={'name': name, 'metadata': {}})
        if r.status_code not in (200, 201):
            # return None on failure (not a uuid-less Bundle) so callers'
            # `if not bundle` guards actually fire
            _logger.error(f'Failed to create bundle: {r.status_code}: {r.text}')
            return None
        return Bundle(api_resource=parse_json(r))

    # PAGINATION
    def get_bitstreams(self, uuid=None, bundle=None, page: Optional[int] = 0, size: Optional[int] = 20,
                       sort=None) -> list:
        """
        Get a specific bitstream UUID, or all bitstreams for a specific bundle
        @param uuid:    UUID of a specific bitstream to retrieve
        @param bundle:  A python Bundle object to parse for bitstream links to retrieve
        @param page:    First page to fetch; every later page is fetched too (default: 0)
        @param size:    Size of results per page (default: 20)
        @return:        list of python Bitstream objects
        """
        url = f'{self.API_ENDPOINT}/core/bitstreams/{uuid}'
        if uuid is None and bundle is None:
            return []
        if uuid is None and isinstance(bundle, Bundle):
            if 'bitstreams' in bundle.links:
                url = bundle.links['bitstreams']['href']
            else:
                url = f'{self.API_ENDPOINT}/core/bundles/{bundle.uuid}/bitstreams'
                _logger.info(
                    f'Cannot find bundle bitstream links, will try to construct manually: {url}')
        # Perform the actual request. By now, our URL and parameter should be properly set
        params: dict[str, Any] = {}
        if size is not None:
            params['size'] = size
        if page is not None:
            params['page'] = page
        if sort is not None:
            params['sort'] = sort
        resources = self._fetch_all_pages(url, params, 'bitstreams', 'bitstreams')
        if resources is None:
            status = getattr(self._last_err, 'status_code', None)
            if status == 404:
                # the bundle (or item) is gone - no bitstreams, a clean empty
                # result rather than a crash. Mirrors get_bundles.
                _logger.info(f'No bitstreams: resource not found (404) [{url}]')
                return []
            # a transient 5xx must NOT masquerade as "no bitstreams"; surface it
            # with status + url so the caller can retry, not an opaque TypeError.
            raise RuntimeError(f'Failed to fetch bitstreams: HTTP {status} [{url}]')
        return [Bitstream(bitstream_resource) for bitstream_resource in resources]

    def create_bitstream(self, bundle=None, name=None, path=None, mime=None,
                         metadata=None, retry: bool = False,
                         timeout=None) -> Optional[Bitstream]:
        """
        Upload a file and create a bitstream for a specified parent bundle, from the uploaded file and
        the supplied metadata.
        This create method is a bit different to the others, it does not use create_dso or the api_post lower level
        methods, instead it has to use a prepared session POST request which will allow the multi-part upload to work
        successfully with the correct byte size and persist the session data.
        This is also why it directly implements the 'retry' functionality instead of relying on api_post.
        @param bundle:      python Bundle object
        @param name:        Bitstream name
        @param path:        Local filesystem path to the file that will be uploaded
        @param mime:        MIME string of the uploaded file
        @param metadata:    Full metadata JSON
        @param retry:       A 'retried' indicator. If the first attempt fails due to an expired or missing auth
                            token, the request will retry once, after the token is refreshed. (default: False)
        @param timeout:     Per-call timeout in seconds for this upload, overriding self.timeout - useful for
                            large files that need longer than the client's default. None (default) falls back
                            to self.timeout. Preserved across the CSRF-retry recursion, so it still applies
                            to the retried request.
        @return:            constructed Bitstream object from the API response, or None if the operation failed.
        """
        # TODO: It is probably wise to allow the bundle UUID to be simply passed as an alternative to having the full
        #  python object as constructed by this REST client, for more flexible usage.
        # TODO: Better error detection and handling for file reading
        if metadata is None:
            metadata = {}
        url = f'{self.API_ENDPOINT}/core/bundles/{bundle.uuid}/bitstreams'
        # open the file in a context manager so the handle is always closed,
        # even if prepare/send raises (it was previously leaked to the GC).
        with open(path, 'rb') as fh:
            files = {'file': (name, fh, mime)}
            properties = {'name': name, 'metadata': metadata, 'bundleName': bundle.name}
            payload = {'properties': dumps(properties) + ';application/json'}
            # copy the session headers so this request's Content-Encoding does
            # not leak onto every subsequent request (and across threads)
            h = dict(self.session.headers)
            h.update({'Content-Encoding': 'gzip', 'User-Agent': self.USER_AGENT})
            req = Request('POST', url, data=payload, headers=h, files=files)
            prepared_req = self.session.prepare_request(req)
            r = self.session.send(prepared_req, proxies=self.proxies,
                                  timeout=timeout if timeout is not None else self.timeout)
        self.update_token(r)
        if not retry and r.status_code in (401, 403):
            if _is_csrf_failure(r):
                _logger.debug("Retrying request with updated CSRF token")
            else:
                self.authenticate()
            return self.create_bitstream(bundle=bundle, name=name, path=path, mime=mime,
                                         metadata=metadata, retry=True, timeout=timeout)

        if r.status_code in (201, 200):
            # Success
            return Bitstream(api_resource=parse_json(r))
        _logger.error(f'Error creating bitstream: {r.status_code}: {r.text}')
        return None

    def download_bitstream(self, uuid=None) -> Optional[requests.Response]:
        """
        Download bitstream and return full response object including headers, and content
        @param uuid:
        @return: full response object including headers, and content
        """
        url = f'{self.API_ENDPOINT}/core/bitstreams/{uuid}/content'
        h = {'User-Agent': self.USER_AGENT, 'Authorization': self.get_short_lived_token()}
        r = self.api_get(url, headers=h)
        if r.status_code == 200:
            return r
        return None

    # PAGINATION
    def get_communities(self, uuid: Optional[str] = None, page: Optional[int] = 0, size: Optional[int] = 20,
                        sort=None, top: bool = False) -> Optional[list]:
        """
        Get communities - either all, for single UUID, or all top-level (ie no sub-communities)
        @param uuid:    string UUID if getting single community
        @param page:    integer page (default: 0)
        @param size:    integer size (default: 20)
        @param top:     whether to restrict search to top communities (default: false)
        @return:        list of communities; None if the single `uuid` is not found (404)
        @raise RuntimeError: any other failed or non-JSON response
        """
        url = f'{self.API_ENDPOINT}/core/communities'
        params: dict[str, Any] = {}
        if size is not None:
            params['size'] = size
        if page is not None:
            params['page'] = page
        if sort is not None:
            params['sort'] = sort
        request_params: dict[str, Any] | None = params
        if uuid is not None:
            if not _is_valid_uuid(uuid):
                _logger.error(f'Invalid community UUID: {uuid}')
                return None
            # Set URL and parameters
            url = f'{url}/{uuid}'
            request_params = None

        if top:
            # Set new URL
            url = f'{url}/search/top'

        _logger.debug(f'Performing get on {url}')
        # Perform actual get; a non-JSON 200 does not set _last_err, so clear a
        # stale 404 first
        self._last_err = None
        r_json = self.fetch_resource(url, request_params)
        if r_json is None:
            self._raise_unless_single_404('communities', url, uuid is not None)
            return None
        # Empty list
        communities = []
        if '_embedded' in r_json:
            if 'communities' in r_json['_embedded']:
                for community_resource in r_json['_embedded']['communities']:
                    communities.append(Community(community_resource))
        elif 'uuid' in r_json:
            # This is a single communities
            communities.append(Community(r_json))
        # Return list (populated or empty)
        return communities

    def create_community(self, parent, data) -> Community:
        """
        Create a community, either top-level or beneath a given parent
        @param parent:  (optional) parent UUID to pass as a parameter to create_dso
        @param data:    Full JSON data for the new community
        @return:        python Community object constructed from the API response
        """
        # TODO: To be consistent with other create methods, this should probably also allow a Community object
        #  to be passed instead of just the UUID as a string
        url = f'{self.API_ENDPOINT}/core/communities'
        params = None
        if parent is not None:
            params = {'parent': parent}
        return Community(api_resource=parse_json(self.create_dso(url, params, data)))

    def get_collections(self, uuid: Optional[str] = None, community=None, page: Optional[int] = 0,
                        size: Optional[int] = 20, sort=None) -> Optional[list]:
        """
        Get collections - all, or single UUID, or for a specific community
        @param uuid:        UUID string. If present, just a single collection is returned (overrides community arg)
        @param community:   Community object. If present (and no uuid present), collections for a community
        @param page:        Integer for page / offset of results. Default: 0
        @param size:        Integer for page size. Default: 20 (same as REST API default)
        @return:            list of Collection objects, or None if the single `uuid` is not found (404)
                            for consistency of handling results, even the uuid search will be a list of one
        @raise RuntimeError: any other failed or non-JSON response
        """
        url = f'{self.API_ENDPOINT}/core/collections'
        params: dict[str, Any] = {}
        if size is not None:
            params['size'] = size
        if page is not None:
            params['page'] = page
        if sort is not None:
            params['sort'] = sort
        request_params: dict[str, Any] | None = params
        # First, handle case of UUID. It overrides the other arguments as it is a request for a single collection
        if uuid is not None:
            if not _is_valid_uuid(uuid):
                _logger.error(f'Invalid collection UUID: {uuid}')
                return None
            # Update URL and parameters
            url = f'{url}/{uuid}'
            request_params = None

        if community is not None and uuid is None:
            if 'collections' in community.links and 'href' in community.links['collections']:
                # Update URL
                url = community.links['collections']['href']

        # Perform the actual request. By now, our URL and parameter should be properly set
        self._last_err = None
        r_json = self.fetch_resource(url, params=request_params)
        if r_json is None:
            self._raise_unless_single_404('collections', url, uuid is not None)
            return None
        # Empty list
        collections = []
        if '_embedded' in r_json:
            # This is a list of collections
            if 'collections' in r_json['_embedded']:
                for collection_resource in r_json['_embedded']['collections']:
                    collections.append(Collection(collection_resource))
        elif 'uuid' in r_json:
            # This is a single collection
            collections.append(Collection(r_json))

        # Return list (populated or empty)
        return collections

    def create_collection(self, parent, data) -> Collection:
        """
        Create collection beneath a given parent community.
        @param parent:  UUID of parent community to pass as a parameter to create_dso
        @param data:    Full JSON data for the new collection
        @return:        python Collection object constructed from the API response
        """
        # TODO: To be consistent with other create methods, this should probably also allow a Community object
        #  to be passed instead of just the UUID as a string
        url = f'{self.API_ENDPOINT}/core/collections'
        params = None
        if parent is not None:
            params = {'parent': parent}
        return Collection(api_resource=parse_json(self.create_dso(url, params, data)))

    def get_item(self, uuid: str) -> Optional[Item]:
        """
        Get an item, given its UUID
        @param uuid:    the UUID of the item
        @return:        the raw API response
        """
        url = f'{self.API_ENDPOINT}/core/items'
        if not _is_valid_uuid(uuid):
            _logger.error(f'Invalid item UUID: {uuid}')
            return None
        url = f'{url}/{uuid}'
        r = self.api_get(url, None, None)
        r_json = parse_json(response=r)
        return Item(r_json)

    def get_item_by_handle(self, handle) -> Optional[Item]:
        """
        Get item based on handle.
        """
        if handle is None:
            return None
        params = {
            "handle": handle
        }
        url = f'{self.API_ENDPOINT}/core/items/search/byHandle'
        try:
            r = self.api_get(url, params, None)
            r_json = parse_json(r)
            if '_embedded' in r_json:
                if 'items' in r_json['_embedded']:
                    items = r_json['_embedded']['items']
                    if len(items) > 0:
                        return Item(items[0])
            return None
        except (TypeError, ValueError):
            _logger.error(f'Invalid item handle: {handle}')
            return None

    def get_items(self, page: Optional[int] = 0, size: Optional[int] = 20) -> list:
        """
        Get all archived items for a logged-in administrator. Admin only! Usually you will want to
        use search or browse methods instead of this method
        @return: A list of items, or an error
        """
        url = f'{self.API_ENDPOINT}/core/items'
        items = []
        params = {}
        if size is not None:
            params['size'] = size
        if page is not None:
            params['page'] = page
        r = self.api_get(url, params=params)
        r_json = parse_json(response=r)
        if '_embedded' in r_json:
            if 'items' in r_json['_embedded']:
                for item_resource in r_json['_embedded']['items']:
                    items.append(Item(item_resource))
        elif 'uuid' in r_json:
            items.append(Item(r_json))
        return items

    def get_owningCollection(self, item_uuid: str) -> Optional[Collection]:
        """
            Get owningCollection
        """
        if not _is_valid_uuid(item_uuid):
            _logger.error(f'Invalid item UUID: {item_uuid}')
            return None
        url = f'{self.API_ENDPOINT}/core/items/{item_uuid}/owningCollection'
        try:
            r = self.api_get(url, None, None)
            if not self.verify_response(r, f"item:{item_uuid}", True):
                return None
            r_json = parse_json(response=r)
            return Collection(r_json)
        except ValueError:
            _logger.error(f'Invalid owningCollection for UUID: {item_uuid}')
            return None

    def create_item(self, parent, item) -> Optional[Item]:
        """
        Create an item beneath the given parent collection
        @param parent:  UUID of parent collection to pass as a parameter to create_dso
        @param item:    python Item object containing all the data and links expected by the REST API
        @return:        Item object constructed from the API response
        """
        url = f'{self.API_ENDPOINT}/core/items'
        if parent is None:
            _logger.error('Need a parent UUID!')
            return None
        params = {'owningCollection': parent}
        if not isinstance(item, Item):
            _logger.error('Need a valid item')
            return None
        r = self.create_dso(url, params=params, data=item.as_dict())
        if r is None or r.status_code != 201:
            # return None on failure (not a uuid-less Item) so callers'
            # `if dso is None` guards actually fire
            return None
        return Item(api_resource=parse_json(r))

    def update_item(self, item) -> Optional[DSpaceObject]:
        """
        Update item. The Item passed to this method contains all the data, identifiers, links necessary to
        perform the update to the API. Note this is a full update, not a patch / partial update operation.
        @param item: python Item object
        @return:
        """
        if not isinstance(item, Item):
            _logger.error('Need a valid item')
            return None
        return self.update_dso(item, params=None)

    def add_metadata(self, dso, field, value, language=None, authority=None,
                     confidence: int = -1, place: Union[int, str] = ''):
        """
        Add metadata to a DSO using the api_patch method (PUT, with path and operation and value)
        :param dso:
        :param field:
        :param value:
        :param language:
        :param authority:
        :param confidence:
        :param place:
        :return:
        """
        if dso is None or field is None or value is None or not isinstance(dso, DSpaceObject):
            # TODO: separate these tests, and add better error handling
            _logger.error('Invalid or missing DSpace object, field or value string')
            return None

        dso_type = type(dso)

        # Place can be 0+ integer, or a hyphen - meaning "last"
        path = f'/metadata/{field}/{place}'
        patch_value = {
            'value': value,
            'language': language,
            'authority': authority,
            'confidence': confidence
        }

        url = dso.links['self']['href']

        r = self.api_patch(
            url=url, operation=self.PatchOperation.ADD, path=path, value=patch_value)

        return dso_type(api_resource=parse_json(r))

    def remove_metadata(self, dso, field, place=None):
        """
        Remove metadata from dso based on metadata field.
        @param dso:   DSpace object to patch
        @param field: metadata field, e.g. dc.title
        @param place: if None, every value of the field is removed. Otherwise only
                      the value at this place - a 0+ integer, or a hyphen meaning "last".
        @return:      DSpace object constructed from the API response
        """
        if dso is None or field is None or not isinstance(dso, DSpaceObject):
            _logger.error('Invalid or missing DSpace object, field or value string')
            return None

        dso_type = type(dso)

        path = f'/metadata/{field}' if place is None else f'/metadata/{field}/{place}'
        url = dso.links['self']['href']

        r = self.api_patch(url=url, operation=self.PatchOperation.REMOVE,
                           path=path, value=None)
        return dso_type(api_resource=parse_json(r))

    def create_user(self, user, token=None) -> Optional[User]:
        """
        Create a user
        @param user:    python User object or Python dict containing all the data and links expected by the REST API
        :param token:   Token if creating new user (optional) from the link in a registration email
        @return:        User object constructed from the API response, None on failure
        """
        url = f'{self.API_ENDPOINT}/eperson/epersons'
        data = user
        if isinstance(user, User):
            data = user.as_dict()
            # TODO: Validation. Note, at least here I will just allow a dict instead of the pointless cast<->cast
            # that you see for other DSO types - still figuring out the best way
        params = None
        if token is not None:
            params = {'token': token}
        created = parse_json(self.create_dso(url, params=params, data=data))
        if not _has_uuid(created):
            return None
        return User(api_resource=created)

    def delete_user(self, user):
        if not isinstance(user, User):
            _logger.error('Must be a valid user')
            return None
        return self.delete_dso(user)

    # PAGINATION
    def get_users(self, page: Optional[int] = 0, size: Optional[int] = 20, sort=None) -> list:
        url = f'{self.API_ENDPOINT}/eperson/epersons'
        users = []
        params = {}
        if size is not None:
            params['size'] = size
        if page is not None:
            params['page'] = page
        if sort is not None:
            params['sort'] = sort
        r = self.api_get(url, params=params)
        r_json = parse_json(response=r)
        if '_embedded' in r_json:
            if 'epersons' in r_json['_embedded']:
                for user_resource in r_json['_embedded']['epersons']:
                    users.append(User(user_resource))
        return users

    def create_group(self, group) -> Optional[Group]:
        """
        Create a group
        @param group:    python Group object or Python dict containing all the data and links expected by the REST API
        @return:         Group object constructed from the API response, None on failure
        """
        url = f'{self.API_ENDPOINT}/eperson/groups'
        data = group
        if isinstance(group, Group):
            data = group.as_dict()
            # TODO: Validation. Note, at least here I will just allow a dict instead of the pointless cast<->cast
            # that you see for other DSO types - still figuring out the best way
        created = parse_json(self.create_dso(url, params=None, data=data))
        if not _has_uuid(created):
            return None
        return Group(api_resource=created)

    def create_submit_group(self, collection) -> Optional[Group]:
        """
        Creates a submitter group for the given collection.
        """
        url = f'{self.API_ENDPOINT}/core/collections/{collection.uuid}/submittersGroup'
        r = self.api_post(url, json={}, params=None)
        if r.status_code == 201:
            return Group(parse_json(r))
        return None

    def add_member(self, group, eperson) -> bool:
        """
        Adds a user (EPerson) as a member of the specified group.

        Args:
            group (Group): The group to which the user will be added.
            eperson (User): The EPerson to be added as a member of the group.

        Returns:
            bool: True if the user was successfully added (HTTP 204), False otherwise.
        """
        if not isinstance(group, Group):
            _logger.error("Provided 'group' is not an instance of Group.")
            return False

        if not isinstance(eperson, User):
            _logger.error("Provided 'eperson' is not an instance of User.")
            return False

        url = f'{self.API_ENDPOINT}/eperson/groups/{group.uuid}/epersons'
        eperson_uri = f'{self.API_ENDPOINT}/epersons/{eperson.uuid}'
        r = self.api_post_uri(url, params=None, uri_list=eperson_uri)
        if r.status_code == 204:
            return True
        _logger.error(f"Failed to add user {eperson.uuid} to group {group.uuid}. "
                      f"Status code: {r.status_code}")
        return False

    def start_workflow(self, workspace_item) -> None:
        url = f'{self.API_ENDPOINT}/workflow/workflowitems'
        res = parse_json(self.api_post_uri(url, params=None, uri_list=workspace_item))
        _logger.debug(res)
        # TODO: WIP

    def update_token(self, r) -> None:
        """
        Refresh / update the XSRF (aka. CSRF) token if DSPACE-XSRF-TOKEN found in response headers
        This is used by all the base methods like api_put,
        See: https://github.com/DSpace/RestContract/blob/main/csrf-tokens.md
        :param r:
        :return:
        """
        if not self.session:
            _logger.debug('Session state not found, setting...')
            self.session = requests.Session()
        if 'DSPACE-XSRF-TOKEN' in r.headers:
            t = r.headers['DSPACE-XSRF-TOKEN']
            _logger.debug(f'Updating XSRF token to {t}')
            # Update headers and cookies
            self.session.headers.update({'X-XSRF-Token': t})
            self.session.cookies.update({'X-XSRF-Token': t})

    def get_short_lived_token(self) -> Optional[str]:
        """
        Get a short-lived (2 min) token in order to request restricted bitstream downloads
        @return: short lived Authorization token
        """
        if not self.session:
            _logger.debug('Session state not found, setting...')
            self.session = requests.Session()

        url = f'{self.API_ENDPOINT}/authn/shortlivedtokens'
        r = self.api_post(url, json=None, params=None)
        r_json = parse_json(r)
        if r_json is not None and 'token' in r_json:
            return r_json['token']

        _logger.error('Could not retrieve short-lived token')
        return None

    def solr_query(self, query, filters=None, fields=None, start: int = 0,
                   rows: int = 999999999):
        if self.solr is None:
            raise RuntimeError(
                'Solr support requires the optional dependency: '
                'pip install "dspace-rest-client[solr]"')
        if fields is None:
            fields = []
        if filters is None:
            filters = []
        return self.solr.search(query, fq=filters, start=start, rows=rows, **{
            'fl': ','.join(fields)
        })

    def get_items_from_collection(self, collection_id, page: Optional[int] = 0,
                                  size: Optional[int] = 1000) -> list:
        """
        Get all items
        @return:        list of Item objects
        """
        url = f'{self.API_ENDPOINT}/discover/search/objects?sort=dc.date.accessioned,DESC&page={page}&size={size}&scope={collection_id}&dsoType=ITEM&embed=thumbnail'

        items = []
        r = self.api_get(url)
        r_json = parse_json(r)
        if '_embedded' in r_json:
            if 'searchResult' in r_json['_embedded']:
                if '_embedded' in r_json['_embedded']['searchResult']:
                    for item_resource in r_json['_embedded']['searchResult']['_embedded']['objects']:
                        items.append(Item(item_resource['_embedded']['indexableObject']))

        return items

    def get_bundle_by_name(self, name, item_uuid: str) -> Optional[Bundle]:
        """
        Get a bundle by name for a specific item
        @param name:    Name of the bundle
        @param item_uuid: UUID of the item
        @return:        Bundle object, or None if not found / on error
        """
        url = f'{self.API_ENDPOINT}/core/items/{item_uuid}/bundles'
        r_json = self.fetch_resource(url, params=None)
        if r_json is None:
            _logger.error(f'Failed to fetch bundles [{url}]')
            return None
        if '_embedded' in r_json:
            if 'bundles' in r_json['_embedded']:
                for bundle in r_json['_embedded']['bundles']:
                    if bundle['name'] == name:
                        return Bundle(bundle)
        return None

    def get_resource_policy(self, bundle_uuid: str) -> Optional[dict]:
        """
        Get a resource policy for a specific bundle
        """
        url = f'{self.API_ENDPOINT}/authz/resourcepolicies/search/resource?uuid={bundle_uuid}&embed=eperson&embed=group'
        r = self.api_get(url)
        r_json = parse_json(r)
        if '_embedded' in r_json:
            if 'resourcepolicies' in r_json['_embedded']:
                return r_json['_embedded']['resourcepolicies'][0]
        return None

    def create_resource_policy(self, resource_uuid: str, data, group_uuid=None,
                               eperson_uuid=None) -> bool:
        """
        Creates a resource policy by sending a POST request to the API endpoint.
        """
        url = f'{self.API_ENDPOINT}/authz/resourcepolicies'
        params = {"resource": resource_uuid}
        if group_uuid:
            params["group"] = group_uuid
        if eperson_uuid:
            params["eperson"] = eperson_uuid

        r = self.api_post(url, params=params, json=data)
        if r.status_code == 201:
            return True
        return False

    def update_resource_policy_group(self, policy_id, group_uuid: str) -> requests.Response:
        """
        Update a resource policy with a new group
        """
        url = f'{self.API_ENDPOINT}/authz/resourcepolicies/{policy_id}/group'
        body = f'{self.API_ENDPOINT}/eperson/groups/{group_uuid}'
        r = self.api_put_uri(url, None, body, False)
        return r

    def get_clarinlruallowances(self) -> Optional[list]:
        """
        Fetch all clarinlruallowances.
        """
        url = f'{self.API_ENDPOINT}/core/clarinlruallowances'
        try:
            response = self.api_get(url)
            data = parse_json(response)
            allowances = data.get('_embedded', {}).get('clarinlruallowances')
            if allowances:
                return allowances
        except Exception as e:  # pylint: disable=broad-exception-caught
            _logger.error(f"Error fetching CLARIN LRU allowances [{url}]: {e}")
        return None

    def get_clarinlruallowances_by_bitstream_and_user(
            self, bitstream_uuid: str, user_uuid: str) -> Optional[list]:
        """
        Fetch user allowances for a specific bitstream and user.
        """
        url = f'{self.API_ENDPOINT}/core/clarinlruallowances/search/byBitstreamAndUser'
        params = {'bitstreamUUID': bitstream_uuid, 'userUUID': user_uuid}
        try:
            response = self.api_get(url, params=params)
            data = parse_json(response)
            allowances = data.get('_embedded', {}).get('clarinlruallowances')
            if allowances:
                return allowances
        except Exception as e:  # pylint: disable=broad-exception-caught
            _logger.error(f"Error fetching user allowances: {e}")
        return None

    def create_clarinlruallowances(self, bitstream_uuid: str, metadata_payload=None) -> bool:
        """
        Create clarinlruallowances for a bitstream for the logged-in user by
        managing the bitstream's user metadata.
        @param bitstream_uuid:   target bitstream UUID
        @param metadata_payload: list of {"metadataKey", "metadataValue"} dicts.
                                 Required - there is no meaningful default (the
                                 previous hardcoded "Test" value was leftover
                                 debug data, not usable for real callers).
        """
        if not metadata_payload:
            _logger.error('create_clarinlruallowances requires a metadata_payload')
            return False
        url = f'{self.API_ENDPOINT}/core/clarinusermetadata/manage'
        params = {'bitstreamUUID': bitstream_uuid}
        try:
            response = self.api_post(url, json=metadata_payload, params=params)
            if response.status_code == 200:
                return True
        except Exception as e:  # pylint: disable=broad-exception-caught
            _logger.error(f"Error managing user metadata: {e}")
        return False

    def get_user_by_email(self, email: str) -> Optional[User]:
        """
        Retrieve user details using their email address.
        """
        url = f'{self.API_ENDPOINT}/eperson/epersons/search/byEmail'
        params = {'email': email}
        try:
            response = self.api_get(url, params=params)
            user_data = parse_json(response)
            # an unknown email is a 204 with no body, an error a body without a
            # uuid: neither is a user (User(None) would be a truthy empty model)
            if not user_data or not user_data.get('uuid'):
                return None
            return User(user_data)
        except Exception as e:  # pylint: disable=broad-exception-caught
            _logger.error(f"Error retrieving user by email {email}: {e}")
            return None
