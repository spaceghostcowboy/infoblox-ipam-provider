"""Minimal Infoblox WAPI client: only what the provider needs, on top of requests."""
import logging
import re
from urllib.parse import quote, urlencode

import requests

_REQUIRED_EA = re.compile(r"extensible attribute\s+['\"]?(?P<name>.+?)['\"]?\s+is\s+required", re.I)


class WapiError(Exception):
    """NIOS refused a request. str() is the NIOS message, plus the setting to change if we know it."""

    def __init__(self, method, path, status, text, code=None):
        self.status = status
        self.text = text
        self.code = code
        message = f"Infoblox refused {method} {path} (HTTP {status}): {text}"
        missing = _REQUIRED_EA.search(text or "")
        if missing:
            message += (f" -- add the endpoint property 'EA:{missing.group('name')}' with a value "
                        "to have the provider send this attribute.")
        super().__init__(message)

    @property
    def already_exists(self):
        return "already exists" in (self.text or "").lower()


class Wapi:
    def __init__(self, host, username, password, version="2.7", verify=True, timeout=30, log_calls=False):
        self.base = f"https://{host}/wapi/v{version}/"
        self.timeout = timeout
        self.log_level = logging.INFO if log_calls else logging.DEBUG
        self.session = requests.Session()
        self.session.auth = (username, password)
        self.session.verify = verify
        if verify is False:
            import urllib3
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    def _call(self, method, path, params=None, body=None):
        logging.log(self.log_level, "WAPI %s %s params=%s body=%s", method, path, params, body)
        # Attribute names contain spaces; %20 is unambiguous where '+' is not.
        query = urlencode(params or {}, quote_via=quote)
        response = self.session.request(method, self.base + path, params=query, json=body,
                                        timeout=self.timeout, allow_redirects=False)
        if response.status_code == 401:
            raise WapiError(method, path, 401, "the username or password was rejected")
        try:
            data = response.json()
        except ValueError:
            data = None
        if not 200 <= response.status_code < 300 or data is None:
            detail = data if isinstance(data, dict) else {}
            text = detail.get("text") or detail.get("Error") or response.text[:300] or "no details returned"
            raise WapiError(method, path, response.status_code, text, detail.get("code"))
        return data

    def search(self, object_type, query=None, fields=None, limit=1000):
        params = dict(query or {}, _max_results=limit)
        if fields:
            params["_return_fields"] = ",".join(fields)
        return self._call("GET", object_type, params)

    def first(self, object_type, query=None, fields=None):
        found = self.search(object_type, query, fields, limit=1)
        return found[0] if found else None

    def page(self, object_type, query, fields, size, page_id=None):
        """One page of results, as (objects, next_page_id or None)."""
        params = {"_paging": 1, "_return_as_object": 1, "_max_results": size, "_return_fields": ",".join(fields)}
        params.update({"_page_id": page_id} if page_id else (query or {}))
        data = self._call("GET", object_type, params)
        return data["result"], data.get("next_page_id")

    def get(self, ref, fields):
        """One object by reference, or None if it no longer exists."""
        try:
            return self._call("GET", ref, {"_return_fields": ",".join(fields)})
        except WapiError as e:
            if e.status == 404:
                return None
            raise

    def create(self, object_type, body, fields):
        return self._call("POST", object_type, {"_return_fields": ",".join(fields)}, body)

    def update(self, ref, body, fields):
        return self._call("PUT", ref, {"_return_fields": ",".join(fields)}, body)

    def delete(self, ref):
        return self._call("DELETE", ref)
