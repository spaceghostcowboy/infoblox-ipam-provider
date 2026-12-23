"""An in-memory Infoblox behind requests, so tests cover real URLs, encoding and JSON.

It models the behaviour the provider depends on. It is not proof of how a real grid behaves."""
import ipaddress
import json
from urllib.parse import parse_qsl, unquote, urlsplit

import requests

OWNER = ["VMware resource ID", "VMware NIC index"]


class FakeNios(requests.adapters.BaseAdapter):
    def __init__(self):
        super().__init__()
        self.objects, self.log, self.counter = {}, [], 0
        self.required = {}      # object type -> attribute names the grid insists on
        self.refuse = {}        # object type -> error text for creates
        self.before_create = self.before_append = None
        for name in OWNER:
            self.define(name)

    def define(self, name, **fields):
        self.add("extensibleattributedef", name, {"name": name, "type": "STRING", **fields})

    def add(self, kind, label, fields):
        self.counter += 1
        ref = f"{kind}/id{self.counter}:{label}"
        self.objects[ref] = {"_ref": ref, **fields}
        return ref

    def of(self, kind):
        return [o for r, o in self.objects.items() if r.startswith(kind + "/")]

    def close(self):
        pass

    def send(self, request, **kwargs):
        parts = urlsplit(request.url)
        path = unquote(parts.path.split("/wapi/v2.7/")[1])
        body = json.loads(request.body) if request.body else None
        self.log.append((request.method, path, body))
        try:
            status, data = 200, getattr(self, request.method)(path, dict(parse_qsl(parts.query)), body)
        except LookupError as e:
            status, data = 404, {"Error": str(e), "code": "Client.Ibap.Data.NotFound", "text": str(e)}
        except ValueError as e:
            status, data = 400, {"Error": str(e), "code": "Client.Ibap.Proto", "text": str(e)}
        data = json.loads(json.dumps(data))
        for obj in data if isinstance(data, list) else [data]:
            for address in obj.get("ipv4addrs", []) if isinstance(obj, dict) else []:
                if not address.get("configure_for_dhcp"):
                    address.pop("mac", None)  # NIOS only returns it for DHCP addresses
        response = requests.Response()
        response.status_code, response._content, response.request, response.url = status, json.dumps(data).encode(), request, request.url
        return response

    def used(self):
        ips = {o["ipv4addr"] for k in ("fixedaddress", "record:a") for o in self.of(k)}
        return ips | {a["ipv4addr"] for h in self.of("record:host") for a in h["ipv4addrs"]}

    def pick(self, value):
        if not value.startswith("func:nextavailableip:"):
            return value
        where = value.split(":", 2)[2].split(",")[0]
        if "/" in where:
            candidates = [str(i) for i in ipaddress.ip_network(where).hosts()]
        else:
            low, high = (int(ipaddress.ip_address(i)) for i in where.split("-"))
            candidates = [str(ipaddress.ip_address(i)) for i in range(low, high + 1)]
        for ip in candidates:
            if ip not in self.used():
                return ip
        raise ValueError("Cannot find 1 available IP address(es) in this network.")

    def matches(self, obj, key, value):
        if key.startswith("*"):
            return str(obj.get("extattrs", {}).get(key[1:], {}).get("value")) == value
        if key == "ipv4addr" and "ipv4addrs" in obj:
            return any(a["ipv4addr"] == value for a in obj["ipv4addrs"])
        return str(obj.get(key)) == value

    def GET(self, path, query, body):
        if path in self.objects:
            return self.objects[path]
        if "/" in path:
            raise LookupError(f"Reference {path} not found")
        if path == "ipv4address":
            return [{"ip_address": query["ip_address"]}] if query["ip_address"] in self.used() else []
        terms = {k: v for k, v in query.items() if not k.startswith("_")}
        found = [o for o in self.of(path) if all(self.matches(o, k, v) for k, v in terms.items())]
        size = int(query["_max_results"])
        if "_paging" not in query:
            return found[:size]
        start = int(query.get("_page_id", 0))
        more = {"next_page_id": str(start + size)} if start + size < len(found) else {}
        return {"result": found[start:start + size], **more}

    def check_attributes(self, kind, extattrs):
        for name in self.required.get(kind, []):
            if not (extattrs or {}).get(name, {}).get("value"):
                raise ValueError(f"Extensible attribute {name} is required.")

    def POST(self, kind, query, body):
        if self.before_create:
            hook, self.before_create = self.before_create, None
            hook()
        if kind in self.refuse:
            raise ValueError(self.refuse[kind])
        self.check_attributes(kind, body.get("extattrs"))
        body = json.loads(json.dumps(body))
        if kind == "record:host":
            if any(h["name"] == body["name"] for h in self.of(kind)):
                raise ValueError(f"The record '{body['name']}' already exists.")
            body.setdefault("network_view", "default")
            body["ipv4addrs"] = [self.host_address(a) for a in body["ipv4addrs"]]
            label = body["name"]
        elif kind == "network":
            if body["network"].startswith("func:nextavailablenetwork:"):
                body["network"] = f"10.9.{len(self.of('network'))}.0/{body['network'].rsplit(',', 1)[1]}"
            body["network_container"] = "/"
            label = f"{body['network']}/{body['network_view']}"
        else:
            body["ipv4addr"] = self.pick(body["ipv4addr"])
            label = body["ipv4addr"]
        return self.objects[self.add(kind, label, body)]

    def host_address(self, address):
        address = dict(address, ipv4addr=self.pick(address["ipv4addr"]))
        self.counter += 1
        address["_ref"] = f"record:host_ipv4addr/id{self.counter}:{address['ipv4addr']}"
        return address

    def PUT(self, ref, query, body):
        if ref.startswith("record:host_ipv4addr/"):
            address = next(a for h in self.of("record:host") for a in h["ipv4addrs"] if a["_ref"] == ref)
            address.update(body)
            return address
        obj = self.objects[ref]
        if "ipv4addrs+" in body and self.before_append:
            hook, self.before_append = self.before_append, None
            hook()
        if "extattrs" in body:
            self.check_attributes(ref.split("/")[0], body["extattrs"])
        for key, value in body.items():
            if key == "ipv4addrs+":
                obj["ipv4addrs"] = obj["ipv4addrs"] + [self.host_address(a) for a in value]
            elif key == "ipv4addrs-":
                gone = {a["ipv4addr"] for a in value}
                obj["ipv4addrs"] = [a for a in obj["ipv4addrs"] if a["ipv4addr"] not in gone]
            else:
                obj[key] = value  # extattrs included: a plain PUT replaces them all
        return obj

    def DELETE(self, ref, query, body):
        if ref not in self.objects:
            raise LookupError(f"Reference {ref} not found")
        del self.objects[ref]
        return ref
