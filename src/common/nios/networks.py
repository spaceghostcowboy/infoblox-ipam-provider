"""Collecting networks, ranges and blocks, and creating networks on demand."""
import ipaddress
import json
import logging
from urllib.parse import parse_qsl

from nios.attributes import FIXED, NETWORK, RESOURCE_ID, from_wapi, to_wapi
from nios.records import Undo, comment, owner_of

NETWORK_FIELDS = ["network", "network_view", "comment", "extattrs", "options", "members", "network_container"]
RANGE_FIELDS = ["start_addr", "end_addr", "network", "network_view", "comment", "extattrs", "options", "member",
                "server_association_type"]
CONTAINER_FIELDS = ["network", "network_view", "comment", "extattrs", "options", "network_container"]

# DHCP option -> field in the Aria Automation contract
OPTIONS = {"routers": "gatewayAddress", "domain-name": "domain", "domain-name-servers": "dnsServerAddresses",
           "domain-search": "dnsSearchDomains"}


def _split(value):
    return [part.strip().strip('"') for part in value.split(",") if part.strip()]


def _options(record):
    found = {}
    for option in (record or {}).get("options") or []:
        # Custom options such as domain-search don't carry use_option.
        if option.get("name") in OPTIONS and option.get("value") and option.get("use_option", True):
            found[option["name"]] = option["value"]
    return found


class DhcpOptions:
    """Finds options where NIOS does: the object, its containers, the DHCP member, then the grid."""

    def __init__(self, wapi):
        self.wapi = wapi
        self._cache = {}

    def _lookup(self, object_type, query, fields):
        key = (object_type, json.dumps(query, sort_keys=True))
        if key not in self._cache:
            try:
                self._cache[key] = self.wapi.first(object_type, query, fields)
            except Exception as e:  # the account may not be allowed to read this level
                logging.warning("Can't read %s %s: %s", object_type, query, e)
                self._cache[key] = None
        return self._cache[key]

    def fill(self, record, result, parent=None):
        """parent: the network a range sits in."""
        found = _options(record)
        level, members = record, record.get("members")
        if parent:
            level = self._lookup("network", parent, NETWORK_FIELDS) or {}
            members = level.get("members")
            found = {**_options(level), **found}
        while level and level.get("network_container", "/") != "/" and len(found) < len(OPTIONS):
            level = self._lookup("networkcontainer", {"network": level["network_container"],
                                                      "network_view": level["network_view"]}, CONTAINER_FIELDS)
            found = {**_options(level), **found}
        if members and len(found) < len(OPTIONS):
            if members[0].get("ipv4addr"):
                found = {**_options(self._lookup("member:dhcpproperties", {"ipv4addr": members[0]["ipv4addr"]},
                                                 ["options"])), **found}
            found = {**_options(self._lookup("grid:dhcpproperties", {}, ["options"])), **found}
        for name, value in found.items():
            if name == "domain-name":
                result[OPTIONS[name]] = value
            else:
                values = _split(value)
                if values:
                    result[OPTIONS[name]] = values[0] if name == "routers" else values
        return result


def _tags(record, kind=None):
    tags = [{"key": name, "value": ", ".join(map(str, value)) if isinstance(value, list) else str(value)}
            for name, value in from_wapi(record.get("extattrs")).items()]
    return tags + ([{"key": "range-type", "value": kind}] if kind else [])


def network_result(record, options):
    network = ipaddress.ip_network(record["network"])
    whole = network.prefixlen >= 31  # no network or broadcast address to skip
    return options.fill(record, {
        "id": record["_ref"],
        "name": record["network"],
        "startIPAddress": str(network[0] if whole else network[1]),
        "endIPAddress": str(network[-1] if whole else network[-2]),
        "description": record.get("comment"),
        "ipVersion": "IPv4",
        "addressSpaceId": record["network_view"],
        "subnetPrefixLength": str(network.prefixlen),
        "tags": _tags(record, "network"),
        "properties": {},
    })


def range_result(record, options):
    result = {
        "id": record["_ref"],
        "name": f"{record['start_addr']} - {record['end_addr']}",
        "startIPAddress": record["start_addr"],
        "endIPAddress": record["end_addr"],
        "description": record.get("comment"),
        "ipVersion": "IPv4",
        "addressSpaceId": record["network_view"],
        "subnetPrefixLength": record["network"].split("/")[1],
        "tags": _tags(record, "range"),
        "properties": {},
    }
    return options.fill(record, result, {"network": record["network"], "network_view": record["network_view"]})


def _filter(text):
    return dict(parse_qsl(text)) if text else {}


def collect_ranges(wapi, settings, page_token, size):
    """All networks, then all ranges, one page per call."""
    token = json.loads(page_token) if page_token else {"type": "network", "page": None}
    if token["type"] == "network":
        fields, query, convert = NETWORK_FIELDS, _filter(settings.network_filter), network_result
    else:
        fields, query, convert = RANGE_FIELDS, _filter(settings.range_filter), range_result
    records, next_page = wapi.page(token["type"], query, fields, size, token["page"])

    options, results = DhcpOptions(wapi), []
    for record in records:
        try:
            results.append(convert(record, options))
        except Exception as e:
            logging.error("Skipping %s: %s", record.get("_ref"), e)
    if next_page:
        return results, json.dumps({"type": token["type"], "page": next_page})
    if token["type"] == "network":
        return results, json.dumps({"type": "range", "page": None})
    return results, None


def collect_blocks(wapi, settings, page_token, size):
    records, next_page = wapi.page("networkcontainer", _filter(settings.container_filter), CONTAINER_FIELDS, size, page_token)
    options = DhcpOptions(wapi)
    return [options.fill(record, {
        "id": record["_ref"],
        "name": record["network"],
        "description": record.get("comment"),
        "ipBlockCIDR": record["network"],
        "ipVersion": "IPv4",
        "addressSpaceId": record["network_view"],
        "tags": _tags(record),
    }) for record in records], next_page


def create_network(wapi, settings, resource, allocation):
    owner = {RESOURCE_ID: resource["id"]}
    attributes = {scope: {**settings.attributes.resolve(scope, resource), **owner} for scope in (NETWORK, FIXED)}
    cidr = allocation.get("subnetCidr")
    if cidr:
        return _create_network(wapi, allocation, attributes, cidr, allocation.get("gatewayAddress"))
    last_error = None
    for block in allocation.get("ipBlockIds") or []:
        try:
            pick = f"func:nextavailablenetwork:{block},{allocation['subnetPrefixLength']}"
            return _create_network(wapi, allocation, attributes, pick, None)
        except Exception as e:
            logging.error("Failed to create a network in %s: %s", block, e)
            last_error = e
    raise last_error or Exception("The request has neither a subnet nor any IP blocks")


def _create_network(wapi, allocation, attributes, network, gateway):
    options = [{"name": "domain-name", "value": allocation["domain"], "use_option": True}] if allocation.get("domain") else []
    if allocation.get("dnsServerAddresses"):
        options.append({"name": "domain-name-servers", "value": ",".join(allocation["dnsServerAddresses"]), "use_option": True})
    if allocation.get("dnsSearchDomains"):
        options.append({"name": "domain-search", "value": ",".join(f'"{d}"' for d in allocation["dnsSearchDomains"])})
    if gateway:
        hosts = ipaddress.ip_network(network)
        if ipaddress.ip_address(gateway) not in hosts or \
                (hosts.prefixlen < 31 and ipaddress.ip_address(gateway) in (hosts[0], hosts[-1])):
            raise Exception(f"Gateway {gateway} is not a usable address in {network}")

    view, undo = allocation.get("addressSpaceId") or "default", Undo()
    try:
        created = wapi.create("network", {"network": network, "network_view": view, "options": options, "comment": comment(),
                                          "extattrs": to_wapi(attributes[NETWORK])}, NETWORK_FIELDS)
        undo.add(f"delete {created['_ref']}", lambda: wapi.delete(created["_ref"]))
        if not gateway:
            gateway = str(next(ipaddress.ip_network(created["network"]).hosts()))
        options.append({"name": "routers", "value": gateway, "use_option": True})
        created = wapi.update(created["_ref"], {"options": options}, NETWORK_FIELDS)
        # NIOS doesn't set the gateway aside by itself, and would hand it to a VM.
        wapi.create("fixedaddress", {"ipv4addr": gateway, "network_view": view, "match_client": "RESERVED",
                                     "comment": "Gateway. " + comment(), "extattrs": to_wapi(attributes[FIXED])}, ["ipv4addr"])
        return network_result(created, DhcpOptions(wapi))
    except Exception:
        undo.run()
        raise


def delete_network(wapi, resource, ref):
    network = wapi.get(ref, ["network", "extattrs"])
    if network is None:
        return f"{ref} no longer exists."
    if owner_of(network) != resource["id"]:
        return f"{network['network']} belongs to something else; left as is."
    wapi.delete(ref)
    return f"Deleted network {network['network']}."
