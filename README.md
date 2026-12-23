# Infoblox NIOS IPAM provider for Aria Automation

When Infoblox starts requiring another extensible attribute, you add a row to the endpoint settings. There is no code to change.

This is an independent project, not affiliated with or supported by Infoblox, VMware or Broadcom.

**Status:** 0.1.0. Tested against a simulated Infoblox and in a Linux container. Not yet run against a real NIOS grid or Aria Automation.

## Mapping attributes

Add rows to the endpoint's properties:

| Key | Value | Effect |
| --- | --- | --- |
| `EA:Tenant ID` | `my-tenant` | Sent on every object the provider creates |
| `EA@network:Tenant ID` | `networks` | Overrides it for one kind of object: `host`, `fixed`, `a`, `ptr` or `network` |
| `EA:Cost Center` | `${properties.costCenter\|none}` | Taken from the deployment's custom property, or `none` if it's absent |
| `EA:Owner` | `${resource.owner}` | Also `id`, `name`, `type`, `orgId`, `description` |

A blank value means the attribute isn't sent. A placeholder with no value and no default stops the request before anything is created.

**Validate** compares the mapping with the attribute definitions in Infoblox and reports required attributes that aren't mapped, names that don't exist and values that aren't allowed. Set `Infoblox.IPAM.AttributeCheck` to `warn` to log these instead, or `off` to skip the check. Some cloud attribute rules may not be visible in the definitions; if a create is refused, the error names the property to add.

## Machines that share a DNS name

| `Infoblox.IPAM.sharedHostRecord` in the template | If the name is already taken |
| --- | --- |
| Not set | Machines in the same deployment share the host record. Anything else stops the deployment, which is how leftover records get noticed. |
| `true` | Shares it with machines from other deployments too |
| `false` | Never shares it with another machine |

The first machine creates the host record and the others add their IPs. Deleting a machine removes only its own IP; deleting the last one removes the record. Records that Aria Automation didn't create are never joined.

The deployment is recognised by an ID written in the host record's comment, so keep that part of the comment. If Aria Automation doesn't send a deployment ID with the machine, set the property to `true` instead.

## Before first use

- Infoblox needs two extensible attributes: `VMware resource ID` (String) and `VMware NIC index` (Integer). VMware's provider uses the same ones.
- The Infoblox account needs read access to extensible attribute definitions.

## Differences from VMware's provider

It keeps the same template properties (`Infoblox.IPAM.createFixedAddress`, `Infoblox.IPAM.Network.dnsSuffix` and so on), but:

- Networks created on demand and their gateway reservations also carry the mapped attributes. If a step fails, the new network is removed.
- It only creates records for the machine being deployed. If a host record with that name already exists, the deployment fails with an error instead of adding an IP to it. The exceptions are another NIC of the same machine, and machines that share a name (below). Both keep the attributes already on the record.
- It installs as `InfobloxNIOS`, so it can sit next to the `Infoblox` provider. Networks collected by one endpoint are not moved to the other.

IPv4 only, one IP per NIC.

## Develop

```bash
python3.10 -m venv .venv && .venv/bin/pip install -r requirements/base.txt pytest
.venv/bin/python -m pytest tests
python3 scripts/build.py        # writes dist/InfobloxNIOS-<version>.zip
docker run --rm --platform linux/amd64 -v "$PWD:/w:ro" python:3.10-slim python /w/scripts/linux_check.py
```

The version is set in `scripts/build.py`. Code is in `src/common/nios`; `src/actions` holds a thin entry point per operation.

`src/common/vra_ipam_utils`, `package/abx`, `package/endpoint-schema.json` and `package/logo.png` come from VMware's IPAM SDK 1.1.0. Copyright VMware, Inc.; the SDK's source files are marked Apache License 2.0 ([full text](src/common/vra_ipam_utils/LICENSE)). `ipam.py` has one fix, noted in its header; the action descriptors and endpoint form are adapted.

## License

[Apache License 2.0](LICENSE). See [NOTICE](NOTICE) for the parts that come from VMware's SDK.
