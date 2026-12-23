import importlib.util
import json
import pathlib
import sys

import pytest
import requests

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src/common"), str(ROOT / "tests")]

from fake_nios import OWNER, FakeNios  # noqa: E402

NET = "network/abc:10.0.0.0/24/default"
RANGE = "range/abc:10.0.0.50/10.0.0.51/default"
CLOUD = {"EA:Tenant ID": "acme", "EA:Cloud API Owned": "False", "EA:CMP Type": "VMware"}
SAME_NAME = {"Infoblox.IPAM.Network1.hostnameNicSuffix": ""}  # both NICs use one host record
CLOUD_NAMES = ["Tenant ID", "Cloud API Owned", "CMP Type"]


class Context:
    def request(self, link, operation, body):
        if link.startswith("/core/auth"):
            return {"status": 200, "content": json.dumps({"privateKeyId": "u", "privateKey": "p"})}
        return {"status": 200, "content": json.dumps({"totalCount": 1, "documents": {"x": {"domain": "corp.test"}}})}


@pytest.fixture
def nios(monkeypatch):
    fake = FakeNios()
    monkeypatch.setattr(requests.Session, "get_adapter", lambda self, url: fake)
    return fake


def run(action, settings=None, **inputs):
    spec = importlib.util.spec_from_file_location("source", ROOT / f"src/actions/{action}/source.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    endpoint = {"id": "ep", "authCredentialsLink": "/core/auth/credentials/1", "endpointProperties": {
        "hostName": "nios.test",
        "properties": json.dumps([{"prop_key": k, "prop_value": v} for k, v in (settings or {}).items()])}}
    return module.handler(Context(), endpoint if action == "validate_endpoint" else {"endpoint": endpoint, **inputs})


def vm(id="vm1", name="web", **properties):
    return {"id": id, "name": name, "type": "VM", "owner": "ann", "properties": properties}


def allocate(resource, settings=None, ranges=(NET,), nics=1, **extra):
    return run("allocate_ip", settings, resourceInfo=resource, ipAllocations=[
        {"id": f"a{n}", "ipRangeIds": list(ranges), "nicIndex": str(n), "size": "1", **extra} for n in range(nics)])["ipAllocations"]


def release(resource, ip, range_id=NET):
    return run("deallocate_ip", resourceInfo=resource,
               ipDeallocations=[{"id": "d", "ipRangeId": range_id, "ipAddress": ip}])["ipDeallocations"][0]["message"]


def values(obj):
    return {k: v["value"] for k, v in obj["extattrs"].items()}


# --- the failure this provider exists for ---

def test_new_required_attribute_is_a_settings_change(nios):
    nios.required["record:host"] = CLOUD_NAMES + ["Cost Center"]
    with pytest.raises(Exception, match="'EA:Cost Center'"):
        allocate(vm(), CLOUD)
    assert not nios.of("record:host")
    allocate(vm(costCenter="42"), {**CLOUD, "EA:Cost Center": "${properties.costCenter}"})
    assert values(nios.of("record:host")[0]) == {"Tenant ID": "acme", "Cloud API Owned": "False", "CMP Type": "VMware",
                                                "Cost Center": "42", "VMware resource ID": "vm1", "VMware NIC index": "0"}


@pytest.mark.parametrize("properties, kinds", [
    ({}, ["record:host"]),
    ({"Infoblox.IPAM.createFixedAddress": "true"}, ["fixedaddress"]),
    ({"Infoblox.IPAM.createAddressRecord": "true"}, ["record:a"]),
    ({"Infoblox.IPAM.createAddressAndPtrRecords": True}, ["record:a", "record:ptr"]),
    ({"Infoblox.IPAM.createFixedAddress": "true", "Infoblox.IPAM.createAddressAndPtrRecords": "true"},
     ["fixedaddress", "record:a", "record:ptr"]),
])
def test_every_record_type_carries_attributes_and_is_released(nios, properties, kinds):
    nios.required = {k: CLOUD_NAMES for k in ("record:host", "fixedaddress", "record:a", "record:ptr")}
    result = allocate(vm(**properties), CLOUD)[0]
    created = [ref.split("/")[0] for ref in nios.objects if not ref.startswith("extensible")]
    assert created == kinds
    assert result["ipAddresses"] == ["10.0.0.1"]
    release(vm(**properties), "10.0.0.1")
    assert not nios.used() and not nios.of("record:ptr")


def test_on_demand_network_and_gateway_carry_attributes(nios):
    nios.required = {"network": CLOUD_NAMES, "fixedaddress": CLOUD_NAMES}
    subnet = {"id": "s1", "name": "net", "type": "SUBNET"}
    request = {"ipBlockIds": ["networkcontainer/a", "networkcontainer/b"], "subnetPrefixLength": 28, "addressSpaceId": "default"}
    result = run("allocate_ip_range", CLOUD, resourceInfo=subnet, ipRangeAllocation=request)["ipRange"]
    assert (result["startIPAddress"], result["endIPAddress"], result["gatewayAddress"]) == ("10.9.0.1", "10.9.0.14", "10.9.0.1")
    assert nios.of("fixedaddress")[0]["match_client"] == "RESERVED"
    message = run("deallocate_ip_range", resourceInfo={**subnet, "id": "other"}, ipRangeDeallocation={"ipRangeId": result["id"]})
    assert "left as is" in message["message"] and nios.of("network")
    run("deallocate_ip_range", resourceInfo=subnet, ipRangeDeallocation={"ipRangeId": result["id"]})
    assert not nios.of("network")


def test_failed_gateway_leaves_no_network_behind(nios):
    nios.required = {"fixedaddress": ["Tenant ID"]}
    with pytest.raises(Exception, match="EA:Tenant ID"):
        run("allocate_ip_range", resourceInfo={"id": "s1", "name": "n", "type": "SUBNET"}, ipRangeAllocation={
            "ipBlockIds": ["networkcontainer/a", "networkcontainer/b"], "subnetPrefixLength": 24, "addressSpaceId": "default"})
    assert not nios.of("network")


# --- shared host records ---

def test_appending_keeps_attributes_and_fills_missing_ones(nios):
    machine = vm("vm1", **SAME_NAME)
    allocate(machine)
    host = nios.of("record:host")[0]
    host["extattrs"]["Owner"] = {"value": "dba-team"}
    nios.required["record:host"] = CLOUD_NAMES
    assert allocate(machine, CLOUD, nicIndex="1")[0]["ipAddresses"] == ["10.0.0.2"]
    assert values(host) == {"Owner": "dba-team", "Tenant ID": "acme", "Cloud API Owned": "False", "CMP Type": "VMware",
                            "VMware resource ID": "vm1", "VMware NIC index": "-1"}
    assert "Removed" in release(machine, "10.0.0.1")
    assert "Deleted" in release(machine, "10.0.0.2")


def test_wont_join_another_machines_record(nios):
    allocate(vm("vm1"))
    before = json.dumps(nios.of("record:host"))
    with pytest.raises(Exception, match="belongs to another machine"):
        allocate(vm("vm2"))
    assert json.dumps(nios.of("record:host")) == before


@pytest.mark.parametrize("dhcp", ["true", "false"])
def test_load_balanced_machines_share_a_record_even_when_simultaneous(nios, dhcp):
    def member(n):
        return vm(f"vm{n}", **{"Infoblox.IPAM.sharedHostRecord": "true", "Infoblox.IPAM.Network.enableDhcp": dhcp})
    ips = {}
    def deploy(n):
        ips[n] = allocate(member(n), CLOUD)[0]["ipAddresses"][0]
    nios.before_create = lambda: deploy(1)   # vm1 creates the record just before vm2 tries to
    nios.before_append = lambda: deploy(3)   # and vm3 joins just before vm2 does
    deploy(2)
    host, = nios.of("record:host")
    assert len(set(ips.values())) == 3 and {a["ipv4addr"] for a in host["ipv4addrs"]} == set(ips.values())
    assert all(a["configure_for_dhcp"] is (dhcp == "true") for a in host["ipv4addrs"])
    assert values(host)["VMware resource ID"] == "multiple" and values(host)["Tenant ID"] == "acme"

    run("update_record", resourceInfo=member(2), addressInfos=[
        {"nicIndex": 0, "address": ips[2], "macAddress": "00:50:56:00:00:02", "addressSpaceId": "default"}])
    assert [a["ipv4addr"] for a in host["ipv4addrs"] if a.get("mac") == "00:50:56:00:00:02"] == [ips[2]]
    release(member(1), ips[1])
    assert nios.used() == {ips[2], ips[3]}
    release(member(2), ips[2])
    release(member(3), ips[3])
    assert not nios.of("record:host")


def test_one_deployment_shares_automatically_but_leftovers_are_caught(nios):
    def member(n, deployment, **extra):
        return vm(f"vm{n}", **{"__composition_context_id": deployment, **extra})
    allocate(member(1, "dep-1"))
    allocate(member(2, "dep-1"))
    linked = vm("vm3", **{"__deploymentLink": "/resources/deployments/dep-1"})
    assert allocate(linked)[0]["ipAddresses"] == ["10.0.0.3"]
    for outsider in (member(4, "dep-2"), member(5, "dep"), vm("vm6"), member(7, "dep-1", **{"Infoblox.IPAM.sharedHostRecord": "false"})):
        with pytest.raises(Exception, match="belongs to another machine"):
            allocate(outsider)
    assert allocate(member(8, "dep-2", **{"Infoblox.IPAM.sharedHostRecord": "true"}))[0]["ipAddresses"] == ["10.0.0.4"]
    assert len(nios.of("record:host")) == 1


def test_sharing_still_wont_join_a_record_made_by_hand(nios):
    nios.POST("record:host", {}, {"name": "web.corp.test", "view": "default", "ipv4addrs": [{"ipv4addr": "10.0.0.9"}]})
    with pytest.raises(Exception, match="wasn't created by Aria"):
        allocate(vm(**{"Infoblox.IPAM.sharedHostRecord": "true"}))
    assert nios.used() == {"10.0.0.9"}


def test_releases_records_vmwares_provider_shared(nios):
    allocate(vm("vm1"))
    nios.of("record:host")[0]["extattrs"]["VMware resource ID"] = {"value": "multiple"}
    assert "Deleted" in release(vm("vm2"), "10.0.0.1")


def test_wont_touch_a_host_it_does_not_own(nios):
    nios.POST("record:host", {}, {"name": "web.corp.test", "view": "default", "ipv4addrs": [{"ipv4addr": "10.0.0.9"}]})
    with pytest.raises(Exception, match="wasn't created by Aria"):
        allocate(vm())
    assert "left as is" in release(vm(), "10.0.0.9")
    assert nios.used() == {"10.0.0.9"}


def test_lost_race(nios):
    machine = vm("vm1", **SAME_NAME)
    nios.before_create = lambda: allocate(machine, nicIndex="1")
    assert allocate(machine)[0]["ipAddresses"] == ["10.0.0.2"]
    assert len(nios.of("record:host")) == 1
    nios.before_create = lambda: allocate(vm("vm2", "db"))
    with pytest.raises(Exception, match="belongs to another"):
        allocate(vm("vm3", "db"))


# --- rollback and ranges ---

def test_second_nic_failure_rolls_back_the_first(nios):
    nic2 = {"id": "a1", "ipRangeIds": [RANGE], "nicIndex": "1", "size": "1", "start": "10.0.0.99"}
    with pytest.raises(Exception, match="not in"):
        run("allocate_ip", resourceInfo=vm(), ipAllocations=[{"id": "a0", "ipRangeIds": [NET], "nicIndex": "0", "size": "1"}, nic2])
    assert not nios.used()


def test_append_rollback_restores_the_record(nios):
    machine = vm("vm1", **SAME_NAME)
    allocate(machine)
    bad = {"id": "b", "ipRangeIds": ["bogus"], "nicIndex": "2", "size": "1"}
    with pytest.raises(Exception):
        run("allocate_ip", resourceInfo=machine, ipAllocations=[{"id": "a", "ipRangeIds": [NET], "nicIndex": "1", "size": "1"}, bad])
    assert nios.used() == {"10.0.0.1"}
    assert values(nios.of("record:host")[0])["VMware NIC index"] == "0"


def test_ptr_failure_removes_a_record_and_full_range_moves_on(nios):
    nios.refuse["record:ptr"] = "no reverse zone"
    with pytest.raises(Exception, match="no reverse zone"):
        allocate(vm(**{"Infoblox.IPAM.createAddressAndPtrRecords": "true"}))
    assert not nios.used()
    for n in range(3):
        allocate(vm(f"v{n}", f"n{n}"), ranges=[RANGE, NET])
    assert nios.used() == {"10.0.0.50", "10.0.0.51", "10.0.0.1"}


def test_requested_ip(nios):
    assert allocate(vm(), start="10.0.0.7")[0]["ipAddresses"] == ["10.0.0.7"]
    with pytest.raises(Exception, match="already in use"):
        allocate(vm("vm2", "db"), start="10.0.0.7")


def test_names_per_nic_and_without_dns(nios):
    allocate(vm(), nics=2)
    assert [h["name"] for h in nios.of("record:host")] == ["web.corp.test", "web-1.corp.test"]
    released = run("deallocate_ip", resourceInfo=vm(), ipDeallocations=[
        {"id": f"d{n}", "ipRangeId": NET, "ipAddress": f"10.0.0.{n + 1}"} for n in range(2)])
    assert len(released["ipDeallocations"]) == 2 and not nios.used()
    allocate(vm("vm3", "plain", **{"Infoblox.IPAM.Network.enableDns": "false"}))
    host = nios.of("record:host")[-1]
    assert host["name"] == "plain" and "view" not in host and host["network_view"] == "default"


@pytest.mark.parametrize("properties", [{}, {"Infoblox.IPAM.createFixedAddress": "true"}])
def test_update_sets_only_the_mac(nios, properties):
    allocate(vm(**properties), CLOUD)
    before = values((nios.of("record:host") + nios.of("fixedaddress"))[0])
    run("update_record", resourceInfo=vm(**properties), addressInfos=[
        {"nicIndex": 0, "address": "10.0.0.1", "macAddress": "00:50:56:00:00:01", "addressSpaceId": "default"}])
    record = (nios.of("record:host") + nios.of("fixedaddress"))[0]
    assert (record.get("ipv4addrs") or [record])[0]["mac"] == "00:50:56:00:00:01"
    assert values(record) == before


# --- validation and mapping ---

def define_cloud(nios, flags="CM"):
    nios.define("Tenant ID", flags=flags)
    nios.define("CMP Type", flags=flags)
    nios.define("Cloud API Owned", flags=flags, type="ENUM", list_values=[{"value": "True"}, {"value": "False"}])


def test_validation_names_what_is_missing(nios):
    define_cloud(nios)
    with pytest.raises(Exception, match="requires 'Tenant ID'"):
        run("validate_endpoint")
    assert run("validate_endpoint", CLOUD)["statusCode"] == "200"
    assert run("validate_endpoint", {"Infoblox.IPAM.AttributeCheck": "warn"})["statusCode"] == "200"


@pytest.mark.parametrize("settings, message", [
    ({**CLOUD, "EA:Cloud API Owned": "no"}, "only allows: True, False"),
    ({**CLOUD, "EA:Tennant": "x"}, "no extensible attribute with that name"),
    ({**CLOUD, "EA@network:Tenant ID": None}, "isn't mapped for: network"),
    ({"EA@vm:Tenant ID": "x"}, "unknown object 'vm'"),
    ({"EA:VMware resource ID": "x"}, "set by the provider"),
])
def test_validation_catches_bad_mappings(nios, settings, message):
    define_cloud(nios)
    with pytest.raises(Exception, match=message):
        run("validate_endpoint", settings)


def test_validation_ignores_requirements_on_other_objects(nios):
    nios.define("Rack", flags="M", allowed_object_types=["Member"])
    assert run("validate_endpoint")["statusCode"] == "200"
    nios.define("Site", flags="M", allowed_object_types=["Network"])
    with pytest.raises(Exception, match="'Site' and it isn't mapped for: network"):
        run("validate_endpoint")


def test_validation_needs_the_ownership_attributes(nios):
    nios.objects.clear()
    with pytest.raises(Exception, match="no extensible attribute 'VMware resource ID'"):
        run("validate_endpoint")


def test_mapping_templates_scopes_and_blanks(nios):
    allocate(vm(), {"EA:Team": "${properties.team|none}/${resource.owner}", "EA:Env": "all", "EA@host:Env": "hosts", "EA:Skip": None})
    assert {k: v for k, v in values(nios.of("record:host")[0]).items() if k not in OWNER} == {"Team": "none/ann", "Env": "hosts"}
    with pytest.raises(Exception, match="needs 'properties.team'"):
        allocate(vm("vm2", "db"), {"EA:Team": "${properties.team}"})
    assert len(nios.of("record:host")) == 1


# --- data collection ---

def test_collects_all_pages_and_inherits_options(nios):
    router = [{"name": "routers", "value": "10.0.0.1", "use_option": True}]
    nios.add("networkcontainer", "c", {"network": "10.0.0.0/8", "network_view": "default", "network_container": "/", "options": [
        {"name": "domain-name", "value": "corp.test", "use_option": True}, {"name": "domain-search", "value": '"a.test","b.test"'}]})
    for n in range(3):
        nios.add("network", f"10.0.{n}.0/24/default", {"network": f"10.0.{n}.0/24", "network_view": "default",
                                                      "network_container": "10.0.0.0/8", "options": router, "extattrs": {"Site": {"value": "X"}}})
    nios.add("range", "r", {"start_addr": "10.0.0.5", "end_addr": "10.0.0.9", "network": "10.0.0.0/24", "network_view": "default"})
    seen, token = [], None
    while True:
        page = run("get_ip_ranges", pagingAndSorting={"maxResults": 2, "pageToken": token})
        seen += page["ipRanges"]
        token = page.get("nextPageToken")
        if not token:
            break
    assert [r["name"] for r in seen] == ["10.0.0.0/24", "10.0.1.0/24", "10.0.2.0/24", "10.0.0.5 - 10.0.0.9"]
    assert all((r["gatewayAddress"], r["domain"], r["dnsSearchDomains"]) == ("10.0.0.1", "corp.test", ["a.test", "b.test"]) for r in seen)
    assert seen[0]["tags"] == [{"key": "Site", "value": "X"}, {"key": "range-type", "value": "network"}]
    filtered = run("get_ip_ranges", {"Infoblox.IPAM.NetworkFilter": "*Site=Y"}, pagingAndSorting={"maxResults": 10})
    assert filtered["ipRanges"] == []
    blocks = run("get_ip_blocks", pagingAndSorting={"maxResults": 10})
    assert blocks["ipBlocks"][0]["ipBlockCIDR"] == "10.0.0.0/8" and "nextPageToken" not in blocks
