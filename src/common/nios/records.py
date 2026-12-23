"""Creating, updating and removing address records.

Every write goes through this module, so every object gets its mapped attributes, and an attribute
someone else set is never dropped."""
import datetime
import logging
import random

from nios import request as req
from nios.attributes import A, FIXED, HOST, NIC_INDEX, PTR, RESOURCE_ID, from_wapi, to_wapi
from nios.wapi import WapiError

HOST_FIELDS = ["name", "view", "network_view", "ipv4addrs", "extattrs", "comment"]
SHARED = "multiple"  # RESOURCE_ID of a host record several machines share; VMware's provider uses the same value
ALL_NICS = -1  # NIC_INDEX of a host record that covers more than one NIC


def comment(resource=None):
    deployment = resource and req.deployment_id(resource)
    return f"Created by Aria Automation at {datetime.datetime.now(datetime.timezone.utc):%Y-%m-%d %H:%M:%S} UTC" + \
        (f" [deployment {deployment}]" if deployment else "")  # read back by may_share_host_record


def random_mac():
    # 02 marks a locally administered address, so it can't clash with real hardware. NIOS needs some
    # MAC on DHCP-enabled addresses; the update action replaces it once the VM has one.
    return "02:" + ":".join(f"{random.randint(0, 255):02x}" for _ in range(5))


def owner_of(record):
    return from_wapi(record.get("extattrs")).get(RESOURCE_ID)


class Undo:
    """Steps that put Infoblox back as it was, newest first."""

    def __init__(self):
        self._steps = []

    def add(self, description, action):
        self._steps.append((description, action))

    def run(self):
        while self._steps:
            description, action = self._steps.pop()
            try:
                logging.info("Rolling back: %s", description)
                action()
            except Exception as e:
                logging.error("Rollback step failed, clean up by hand: %s (%s)", description, e)


class Allocator:
    def __init__(self, wapi, settings, context, resource, undo):
        self.wapi = wapi
        self.settings = settings
        self.context = context
        self.resource = resource
        self.undo = undo

    def allocate(self, allocation):
        """Try each range in turn. A range that fails is cleaned up before the next one is tried."""
        if int(allocation.get("size", 1)) != 1:
            raise Exception("Allocating more than one IP per request isn't supported")
        types = req.record_types(self.resource)
        # Resolved up front, so a mapping mistake is reported before anything is created.
        attributes = {kind: dict(self.settings.attributes.resolve(kind, self.resource),
                                 **{RESOURCE_ID: self.resource["id"], NIC_INDEX: int(allocation["nicIndex"])})
                      for kind in types}
        last_error = None
        for range_id in allocation["ipRangeIds"]:
            undo = Undo()
            try:
                result = self._allocate_from(req.IpSource(range_id), allocation, types, attributes, undo)
                self.undo.add(f"allocation from {range_id}", undo.run)
                return result
            except Exception as e:
                logging.error("Failed to allocate from %s: %s", range_id, e)
                undo.run()
                last_error = e
        raise last_error or Exception("The request has no IP ranges")

    def _allocate_from(self, source, allocation, types, attributes, undo):
        nic, view = allocation["nicIndex"], source.view
        dns = req.enabled(self.resource, nic, "enableDns")
        dhcp = req.enabled(self.resource, nic, "enableDhcp")
        dns_view = req.dns_view(self.resource, nic, view)
        needs_name = dns or A in types
        name = req.hostname(self.resource, nic, source.ref, self.context, self.settings.endpoint_id) \
            if needs_name and types != [FIXED] else self.resource["name"]

        requested = allocation.get("start")
        address = source.address(requested)
        appending = types == [HOST] and self._find_host(name, view, dns_view if dns else None)
        if requested and self.wapi.first("ipv4address", {"ip_address": requested, "network_view": view, "status": "USED"},
                                         ["ip_address"]):
            raise Exception(f"IP {requested} is already in use")

        ip = None
        for kind in types:
            if kind == HOST:
                ip = self._host(name, address, view, dns_view, dns, dhcp, attributes[HOST], appending, undo)
            elif kind == FIXED:
                body = {"name": self.resource["name"], "ipv4addr": address, "network_view": view, "mac": random_mac()}
                ip = self._create("fixedaddress", body, attributes[FIXED], undo)["ipv4addr"]
            elif kind == A:
                ip = self._create("record:a", {"name": name, "view": dns_view, "ipv4addr": ip or address},
                                  attributes[A], undo)["ipv4addr"]
            elif kind == PTR:
                self._create("record:ptr", {"ptrdname": name, "view": dns_view, "ipv4addr": ip}, attributes[PTR], undo)

        result = {"ipAllocationId": allocation["id"], "ipRangeId": source.ref, "ipVersion": "IPv4", "ipAddresses": [ip]}
        if types != [FIXED]:
            result["properties"] = {"Infoblox.IPAM.Network.dnsView": dns_view, "Infoblox.IPAM.RangeId": source.ref}
            suffix = req.dns_suffix(self.resource, nic)
            if suffix:
                result["domain"] = suffix
        return result

    def _create(self, object_type, body, attributes, undo, fields=("ipv4addr",)):
        created = self.wapi.create(object_type, dict(body, extattrs=to_wapi(attributes), comment=comment(self.resource)), fields)
        undo.add(f"delete {created['_ref']}", lambda: self.wapi.delete(created["_ref"]))
        logging.info("Created %s", created["_ref"])
        return created

    def _find_host(self, name, network_view, dns_view):
        query = {"name": name.lower(), "network_view": network_view}
        if dns_view:
            query["view"] = dns_view
        return self.wapi.first("record:host", query, HOST_FIELDS)

    def _host(self, name, address, network_view, dns_view, dns, dhcp, attributes, existing, undo):
        entry = {"ipv4addr": address, "configure_for_dhcp": dhcp}
        if dhcp:
            entry["mac"] = random_mac()
        if not existing:
            # A host without DNS belongs to a network view only; naming a DNS view would be rejected.
            where = {"view": dns_view} if dns else {"network_view": network_view}
            try:
                created = self._create("record:host", dict(where, name=name, configure_for_dns=dns, ipv4addrs=[entry]),
                                       attributes, undo, HOST_FIELDS)
                return created["ipv4addrs"][0]["ipv4addr"]
            except WapiError as e:
                # Another request for the same name can win the race between our search and our create.
                existing = e.already_exists and self._find_host(name, network_view, dns_view if dns else None)
                if not existing:
                    raise
        return self._append_to_host(existing, entry, attributes, undo)

    def _append_to_host(self, host, entry, attributes, undo):
        """Add an IP to the host record that already has this name.

        That's expected for another NIC of the same machine, or for load-balanced machines: those in one
        deployment, or with Infoblox.IPAM.sharedHostRecord set. Otherwise it is a leftover or a clash, and
        joining it would make DNS answer with somebody else's IP."""
        owner = owner_of(host)
        same_machine = owner == attributes[RESOURCE_ID]
        if not owner:
            raise Exception(f"Host record {host['name']} already exists and wasn't created by Aria Automation. "
                            "Rename the new machine, or remove that record.")
        if not same_machine and not req.may_share_host_record(self.resource, host.get("comment")):
            raise Exception(f"Host record {host['name']} already exists and belongs to another machine. Rename "
                            "the new machine or remove that record. If they are meant to share the name, set "
                            "Infoblox.IPAM.sharedHostRecord to true in the template.")
        before = {a["ipv4addr"] for a in host["ipv4addrs"]}
        original = from_wapi(host.get("extattrs"))
        # Keep what's there; only fill in attributes the record predates.
        merged = {**attributes, **original, NIC_INDEX: ALL_NICS, RESOURCE_ID: owner if same_machine else SHARED}
        # Machines deployed together join at the same moment, so several IPs can be new. Our MAC tells
        # which is ours, but NIOS only returns it for DHCP addresses: DHCP is switched off afterwards.
        mac = entry.get("mac") or random_mac()
        marked = dict(entry, mac=mac, configure_for_dhcp=True)
        updated = self.wapi.update(host["_ref"], {"ipv4addrs+": [marked], "extattrs": to_wapi(merged)}, HOST_FIELDS)
        added = [a for a in updated["ipv4addrs"]
                 if a["ipv4addr"] not in before and (a.get("mac") or "").lower() == mac]
        if len(added) != 1:
            raise Exception(f"Couldn't tell which IP was added to {host['name']}: {[a['ipv4addr'] for a in added]}")
        ip = added[0]["ipv4addr"]
        # Attributes filled in above stay: the grid may refuse an update that takes them away again.
        restored = {**merged, **original}
        undo.add(f"remove {ip} from {host['name']}", lambda: self.wapi.update(
            updated["_ref"], {"ipv4addrs-": [{"ipv4addr": ip}], "extattrs": to_wapi(restored)}, HOST_FIELDS))
        if not entry["configure_for_dhcp"]:
            self.wapi.update(added[0]["_ref"], {"configure_for_dhcp": False}, ["ipv4addr"])
        return ip


def resource_id_for_release(resource):
    """Machines migrated from vRA 7 were recorded under a different id."""
    return req.prop(resource, "__IPAM.Migration.ExtensibilityKey") or \
        req.prop(resource, "__Infoblox.IPAM.Migration.ExtensibilityKey") or resource["id"]


def release(wapi, resource, range_id, ip):
    """Remove every record this resource owns for an IP. Records owned by anything else are left alone."""
    resource_id = resource_id_for_release(resource)
    view = req.IpSource(range_id).view
    messages = []

    for host in wapi.search("record:host", {"ipv4addr": ip, "network_view": view}, HOST_FIELDS):
        if owner_of(host) not in (resource_id, SHARED):
            messages.append(f"Host record {host['name']} belongs to something else; left as is.")
        elif len(host["ipv4addrs"]) == 1:
            wapi.delete(host["_ref"])
            messages.append(f"Deleted host record {host['name']}.")
        else:
            wapi.update(host["_ref"], {"ipv4addrs-": [{"ipv4addr": ip}]}, HOST_FIELDS)
            messages.append(f"Removed {ip} from host record {host['name']}.")

    mine = {"ipv4addr": ip, f"*{RESOURCE_ID}": resource_id}
    for object_type, label, extra in (("record:ptr", "PTR record", {}), ("record:a", "A record", {}),
                                      ("fixedaddress", "fixed address", {"network_view": view})):
        for record in wapi.search(object_type, dict(mine, **extra), ["ipv4addr"]):
            wapi.delete(record["_ref"])
            messages.append(f"Deleted {label} for {ip}.")
    return " ".join(messages) or f"No Infoblox records found for {ip}."


def set_mac(wapi, resource, info):
    """Swap the placeholder MAC for the real one after the VM is built."""
    types = req.record_types(resource)
    ip, view, mac = info["address"], info.get("addressSpaceId") or "default", info.get("macAddress")
    if not mac:
        return f"No MAC address was given for {ip}."
    if FIXED in types:
        fixed = wapi.first("fixedaddress", {"ipv4addr": ip, "network_view": view, f"*{RESOURCE_ID}": resource["id"]},
                           ["ipv4addr"])
        if not fixed:
            raise Exception(f"No fixed address for {ip} belongs to {resource['id']}")
        wapi.update(fixed["_ref"], {"mac": mac, "match_client": "MAC_ADDRESS"}, ["mac"])
        return f"Set the MAC of fixed address {ip}."
    if HOST not in types:
        return "A and PTR records have no MAC address."
    host = wapi.first("record:host", {"ipv4addr": ip, "network_view": view}, HOST_FIELDS)
    if not host:
        raise Exception(f"No host record for {ip} in network view {view}")
    if owner_of(host) not in (resource["id"], SHARED):
        raise Exception(f"Host record {host['name']} for {ip} doesn't belong to {resource['id']}")
    # Updating the address itself leaves the host's other fields and attributes untouched.
    address = next(a for a in host["ipv4addrs"] if a["ipv4addr"] == ip)
    wapi.update(address["_ref"], {"mac": mac}, ["ipv4addr", "mac"])
    return f"Set the MAC of {ip} on host record {host['name']}."
