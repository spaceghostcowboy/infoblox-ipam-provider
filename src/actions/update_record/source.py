from nios.config import Settings
from nios.records import set_mac
from vra_ipam_utils.ipam import IPAM


def handler(context, inputs):
    IPAM.do_update_record = do_update_record
    return IPAM(context, inputs).update_record()


def do_update_record(self, auth_credentials, cert):
    wapi = Settings(self.inputs).connect(auth_credentials, cert)
    return {"updateResults": [set_mac(wapi, self.inputs["resourceInfo"], info) for info in self.inputs["addressInfos"]]}
