"""Endpoint settings, read once per action."""
import json

from nios.attributes import AttributeMap
from nios.wapi import Wapi

CHECK_MODES = ("enforce", "warn", "off")


def is_true(value):
    return str(value).strip().lower() == "true"


class Settings:
    def __init__(self, inputs):
        endpoint = inputs.get("endpoint", inputs)
        self.endpoint_id = endpoint.get("id")
        self.host = endpoint["endpointProperties"]["hostName"].strip()
        rows = endpoint["endpointProperties"].get("properties") or "[]"
        rows = json.loads(rows) if isinstance(rows, str) else rows
        # The form sends null for cells that were left empty.
        properties = {row["prop_key"]: row.get("prop_value") or "" for row in rows if row.get("prop_key")}

        def setting(name, default=""):
            return str(properties.get("Infoblox.IPAM." + name, "")).strip() or default

        self.version = setting("WAPIVersion", "2.7").lstrip("v")
        self.timeout = int(setting("HTTPTimeout", "30"))
        self.log_calls = is_true(setting("LogApiCallsAsInfo"))
        self.skip_certificate_check = is_true(setting("DisableCertificateCheck"))
        self.network_filter = setting("NetworkFilter")
        self.range_filter = setting("RangeFilter")
        self.container_filter = setting("NetworkContainerFilter")
        self.attribute_check = setting("AttributeCheck", "enforce").lower()
        if self.attribute_check not in CHECK_MODES:
            raise ValueError(f"Infoblox.IPAM.AttributeCheck must be one of: {', '.join(CHECK_MODES)}")
        self.attributes = AttributeMap(properties)

    def connect(self, credentials, cert):
        return Wapi(self.host, credentials["privateKeyId"], credentials["privateKey"], self.version,
                    verify=False if self.skip_certificate_check else cert,
                    timeout=self.timeout, log_calls=self.log_calls)
