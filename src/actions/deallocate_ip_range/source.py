from nios.config import Settings
from nios.networks import delete_network
from vra_ipam_utils.ipam import IPAM


def handler(context, inputs):
    IPAM.do_deallocate_ip_range = do_deallocate_ip_range
    return IPAM(context, inputs).deallocate_ip_range()


def do_deallocate_ip_range(self, auth_credentials, cert):
    wapi = Settings(self.inputs).connect(auth_credentials, cert)
    return {"message": delete_network(wapi, self.inputs["resourceInfo"], self.inputs["ipRangeDeallocation"]["ipRangeId"])}
