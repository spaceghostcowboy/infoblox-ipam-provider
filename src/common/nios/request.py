"""What a deployment asked for: record types, names and DNS settings from its custom properties.

Property names match VMware's Infoblox provider, so existing templates keep working."""
import ipaddress
import json
import logging
import urllib.parse

from nios.attributes import A, FIXED, HOST, PTR
from nios.config import is_true


def prop(resource, name, default=None):
    return (resource.get("properties") or {}).get(name, default)


def nic_prop(resource, nic_index, name):
    """A per-NIC setting, falling back to the one for all NICs."""
    return prop(resource, f"Infoblox.IPAM.Network{nic_index}.{name}") or prop(resource, f"Infoblox.IPAM.Network.{name}")


def record_types(resource):
    """Which records to create, in order. VMs get a host record unless the template says otherwise;
    anything else (a load balancer, say) gets a fixed address."""
    def wants(name):
        return is_true(prop(resource, "Infoblox.IPAM." + name, ""))

    is_vm = resource.get("type") == "VM"
    fixed, a, a_and_ptr = wants("createFixedAddress"), wants("createAddressRecord"), wants("createAddressAndPtrRecords")
    if wants("createHostRecord") or (is_vm and not (fixed or a or a_and_ptr)):
        return [HOST]
    types = [FIXED] if fixed or not is_vm else []
    if a or a_and_ptr:
        types.append(A)
    if a_and_ptr:
        types.append(PTR)
    return types


def deployment_id(resource):
    """The deployment this resource belongs to, or None if Aria Automation didn't say."""
    return prop(resource, "__composition_context_id") or \
        (prop(resource, "__deploymentLink") or "").rstrip("/").rpartition("/")[2] or None


def may_share_host_record(resource, record_comment):
    """Machines in one deployment may share a name. The template can widen that to any deployment, or forbid it."""
    choice = prop(resource, "Infoblox.IPAM.sharedHostRecord")
    if choice not in (None, ""):
        return is_true(choice)
    deployment = deployment_id(resource)
    return bool(deployment) and f"[deployment {deployment}]" in (record_comment or "")


def enabled(resource, nic_index, name):
    value = nic_prop(resource, nic_index, name)
    return True if value in (None, "") else is_true(value)


def dns_view(resource, nic_index, network_view):
    return nic_prop(resource, nic_index, "dnsView") or \
        ("default" if network_view == "default" else f"default.{network_view}")


def dns_suffix(resource, nic_index):
    return nic_prop(resource, nic_index, "dnsSuffix")


def hostname(resource, nic_index, range_id, context, endpoint_id):
    suffix = dns_suffix(resource, nic_index) or _range_domain(range_id, context, endpoint_id)
    name = resource.get("hostName") or resource["name"]
    if name.lower().endswith("." + suffix.lower()):
        return name
    nic_suffix = prop(resource, f"Infoblox.IPAM.Network{nic_index}.hostnameNicSuffix")
    if nic_suffix is None:
        nic_suffix = f"-{nic_index}" if int(nic_index) > 0 else ""
    return f"{name}{nic_suffix}.{suffix}"


def _range_domain(range_id, context, endpoint_id):
    """The domain Aria Automation stored for this range when it collected it."""
    query = urllib.parse.quote(f"id eq '{range_id}' and endpointLinks.item eq '/resources/endpoints/{endpoint_id}'", safe="")
    response = context.request(f"/provisioning/mgmt/subnet-range?$top=1&$expand=true&$filter={query}", "GET", "")
    if response["status"] != 200:
        raise Exception(f"Couldn't look up range {range_id} in Aria Automation (HTTP {response['status']})")
    documents = json.loads(response["content"]).get("documents") or {}
    domain = next(iter(documents.values()), {}).get("domain")
    if not domain:
        raise Exception(f"No DNS suffix for {range_id}. Set a domain on the network, or the "
                        "Infoblox.IPAM.Network.dnsSuffix property in the template.")
    logging.info("Using domain %s from range %s", domain, range_id)
    return domain


class IpSource:
    """A network or range that addresses come from, parsed from its Infoblox reference."""

    def __init__(self, ref):
        self.ref = ref
        parts = ref.split("/")
        if parts[0] not in ("network", "range") or len(parts) != 4 or ":" not in parts[1]:
            raise Exception(f"'{ref}' is not an Infoblox network or range")
        first = parts[1].split(":", 1)[1]
        self.view = urllib.parse.unquote(parts[3])
        if parts[0] == "network":
            network = ipaddress.ip_network(f"{first}/{parts[2]}")
            self._contains = lambda ip: ip in network
            self.label = str(network)
        else:
            low, high = ipaddress.ip_address(first), ipaddress.ip_address(parts[2])
            self._contains = lambda ip: low <= ip <= high
            self.label = f"{low}-{high}"

    def address(self, requested):
        """The value for ipv4addr: the requested IP, or a call that makes NIOS pick the next free one."""
        if not requested:
            return f"func:nextavailableip:{self.label},{self.view}"
        if not self._contains(ipaddress.ip_address(requested)):
            raise Exception(f"IP {requested} is not in {self.label}")
        return requested
