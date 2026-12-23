from nios.config import Settings
from nios.records import release
from vra_ipam_utils.ipam import IPAM


def handler(context, inputs):
    IPAM.do_deallocate_ip = do_deallocate_ip
    return IPAM(context, inputs).deallocate_ip()


def do_deallocate_ip(self, auth_credentials, cert):
    wapi = Settings(self.inputs).connect(auth_credentials, cert)
    return {"ipDeallocations": [
        {"ipDeallocationId": item["id"],
         "message": release(wapi, self.inputs["resourceInfo"], item["ipRangeId"], item["ipAddress"])}
        for item in self.inputs["ipDeallocations"]]}
