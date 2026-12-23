import logging

import requests

from nios import attributes
from nios.config import Settings
from vra_ipam_utils.exceptions import InvalidCertificateException
from vra_ipam_utils.ipam import IPAM

DEFINITION_FIELDS = ["name", "type", "flags", "allowed_object_types", "list_values", "namespace"]


def handler(context, inputs):
    IPAM.do_validate_endpoint = do_validate_endpoint
    return IPAM(context, inputs).validate_endpoint()


def do_validate_endpoint(self, auth_credentials, cert):
    settings = Settings(self.inputs)
    wapi = settings.connect(auth_credentials, cert)
    try:
        wapi.search("networkview", fields=["name"])
    except requests.exceptions.SSLError as e:
        # Lets Aria Automation show the certificate and ask the administrator to accept it.
        raise InvalidCertificateException(str(e), settings.host, 443) from e

    if settings.attribute_check != "off":
        problems, warnings = attributes.check(
            settings.attributes, wapi.search("extensibleattributedef", fields=DEFINITION_FIELDS, limit=5000))
        for message in warnings + problems:
            logging.warning(message)
        if problems and settings.attribute_check == "enforce":
            raise Exception("Connected, but the extensible attributes need attention: " + " ".join(problems))
    return {"message": "Validated successfully", "statusCode": "200"}
