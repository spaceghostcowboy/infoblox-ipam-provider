"""Extensible attribute mapping.

The administrator maps attributes with endpoint properties, so a new requirement in NIOS is a
settings change and not a new release of this provider:

    EA:Tenant ID           my-tenant                       sent on every object
    EA@network:Tenant ID   networks                        overrides it for networks only
    EA:Cost Center         ${properties.costCenter|none}   from the request, with a default

A blank value means "do not send".
"""
import re

HOST, FIXED, A, PTR, NETWORK = "host", "fixed", "a", "ptr", "network"
SCOPES = (HOST, FIXED, A, PTR, NETWORK)

RESOURCE_ID = "VMware resource ID"
NIC_INDEX = "VMware NIC index"
OWNERSHIP = (RESOURCE_ID, NIC_INDEX)

_KEY = re.compile(r"^EA(?:@(?P<scope>[^:]*))?:(?P<name>.+)$")
_PLACEHOLDER = re.compile(r"\$\{(?P<path>[^}|]+)(?:\|(?P<default>[^}]*))?\}")
_RESOURCE_FIELDS = ("id", "name", "type", "owner", "orgId", "description")


class AttributeConfigError(Exception):
    """The mapping can't be used as written. Raised before anything is changed in Infoblox."""


class AttributeMap:
    def __init__(self, endpoint_properties):
        self._rules = {}  # (scope or None, attribute name) -> template
        for key, value in endpoint_properties.items():
            match = _KEY.match(key.strip())
            if not match:
                if key.strip().upper().startswith("EA:") or key.strip().upper().startswith("EA@"):
                    raise AttributeConfigError(f"Endpoint property '{key}' is not valid. Use 'EA:<attribute name>' "
                                               "or 'EA@<object>:<attribute name>'.")
                continue
            scope, name = match.group("scope"), match.group("name").strip()
            if scope is not None and scope not in SCOPES:
                raise AttributeConfigError(f"Endpoint property '{key}' names an unknown object '{scope}'. "
                                           f"Use one of: {', '.join(SCOPES)}.")
            if name in OWNERSHIP:
                raise AttributeConfigError(f"'{name}' is set by the provider and can't be mapped.")
            self._rules[(scope, name)] = (value or "").strip()

    def templates(self, scope):
        """{attribute name: template} for one kind of object, without the blank ones."""
        merged = {name: value for (rule_scope, name), value in self._rules.items() if rule_scope is None}
        merged.update({name: value for (rule_scope, name), value in self._rules.items() if rule_scope == scope})
        return {name: value for name, value in merged.items() if value}

    def resolve(self, scope, resource):
        """{attribute name: value} to send when creating this kind of object for this resource."""
        values = {}
        for name, template in self.templates(scope).items():
            value = _PLACEHOLDER.sub(lambda m: _lookup(m, name, resource), template).strip()
            if value:
                values[name] = value
        return values


def _lookup(match, attribute, resource):
    path, default = match.group("path").strip(), match.group("default")
    kind, _, key = path.partition(".")
    if kind == "properties" and key:
        value = (resource.get("properties") or {}).get(key)
    elif kind == "resource" and key in _RESOURCE_FIELDS:
        value = resource.get(key)
    else:
        raise AttributeConfigError(f"Attribute '{attribute}' uses '${{{path}}}', which isn't supported. Use "
                                   f"${{properties.<name>}} or ${{resource.<{'|'.join(_RESOURCE_FIELDS)}>}}.")
    if value is None or value == "":
        if default is None:
            raise AttributeConfigError(f"Attribute '{attribute}' needs '{path}', but this request doesn't have it. "
                                       f"Set it in the template, or give a default: ${{{path}|value}}.")
        return default
    return str(value)


def to_wapi(values):
    return {name: {"value": str(value)} for name, value in values.items()}


def from_wapi(extattrs):
    return {name: entry.get("value") for name, entry in (extattrs or {}).items()}


def _scopes_of(allowed_object_types):
    """The kinds of object a definition applies to, or None when it isn't restricted.

    WAPI doesn't publish the list of type names, so they are matched loosely."""
    if not allowed_object_types:
        return None
    scopes = set()
    for name in allowed_object_types:
        plain = re.sub(r"[^a-z0-9]", "", name.lower())
        if plain in ("host", "hostrecord", "dnshost", "recordhost"):
            scopes.add(HOST)
        elif plain.startswith(("fixedaddress", "ipv4fixedaddress")) and "template" not in plain:
            scopes.add(FIXED)
        elif plain in ("a", "arecord", "recorda"):
            scopes.add(A)
        elif plain in ("ptr", "ptrrecord", "recordptr"):
            scopes.add(PTR)
        elif plain in ("network", "ipv4network"):
            scopes.add(NETWORK)
    return scopes


def check(attribute_map, definitions):
    """Compare the mapping with the grid's attribute definitions. Returns (problems, warnings)."""
    problems, warnings = [], []
    by_name = {definition["name"]: definition for definition in definitions}

    for name in OWNERSHIP:
        if name not in by_name:
            problems.append(f"Infoblox has no extensible attribute '{name}'. Create it "
                            f"({'Integer' if name == NIC_INDEX else 'String'}); the provider uses it to track what it owns.")

    mapped = {scope: attribute_map.templates(scope) for scope in SCOPES}
    seen = set()
    for scope in SCOPES:
        for name, template in mapped[scope].items():
            if (name, template) in seen:
                continue
            seen.add((name, template))
            definition = by_name.get(name)
            if definition is None:
                problems.append(f"'{name}' is mapped, but Infoblox has no extensible attribute with that name.")
                continue
            if "${" in template:
                continue
            if definition.get("type") == "ENUM":
                allowed = [entry["value"] for entry in definition.get("list_values") or []]
                if allowed and template not in allowed:
                    problems.append(f"'{name}' is set to '{template}', but Infoblox only allows: {', '.join(allowed)}.")
            elif definition.get("type") == "INTEGER" and not re.fullmatch(r"-?\d+", template):
                problems.append(f"'{name}' is set to '{template}', but Infoblox expects a whole number.")

    for name, definition in by_name.items():
        if "M" not in (definition.get("flags") or "") or name in OWNERSHIP:
            continue
        restricted_to = _scopes_of(definition.get("allowed_object_types"))
        missing = [scope for scope in SCOPES
                   if (restricted_to is None or scope in restricted_to) and name not in mapped[scope]]
        if missing:
            problems.append(f"Infoblox requires '{name}' and it isn't mapped for: {', '.join(missing)}. "
                            f"Add the endpoint property 'EA:{name}'.")
        elif restricted_to == set():
            warnings.append(f"Infoblox requires '{name}' on {', '.join(definition['allowed_object_types'])}; "
                            "the provider doesn't recognise those as objects it creates.")

    # Cloud attributes can be enforced by the grid without carrying the mandatory flag.
    cloud = [name for name in ("Tenant ID", "Cloud API Owned", "CMP Type") if name in by_name]
    unmapped = [name for name in cloud if not any(name in mapped[scope] for scope in SCOPES)]
    if unmapped:
        warnings.append(f"This grid has cloud attributes that aren't mapped: {', '.join(unmapped)}. "
                        "Some NIOS configurations reject new records without them.")
    return problems, warnings
