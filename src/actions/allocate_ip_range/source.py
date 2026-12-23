from nios.config import Settings
from nios.networks import create_network
from vra_ipam_utils.ipam import IPAM


def handler(context, inputs):
    IPAM.do_allocate_ip_range = do_allocate_ip_range
    return IPAM(context, inputs).allocate_ip_range()


def do_allocate_ip_range(self, auth_credentials, cert):
    settings = Settings(self.inputs)
    return {"ipRange": create_network(settings.connect(auth_credentials, cert), settings,
                                      self.inputs["resourceInfo"], self.inputs["ipRangeAllocation"])}
