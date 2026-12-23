from nios.config import Settings
from nios.records import Allocator, Undo
from vra_ipam_utils.ipam import IPAM


def handler(context, inputs):
    IPAM.do_allocate_ip = do_allocate_ip
    return IPAM(context, inputs).allocate_ip()


def do_allocate_ip(self, auth_credentials, cert):
    settings, undo = Settings(self.inputs), Undo()
    allocator = Allocator(settings.connect(auth_credentials, cert), settings, self.context, self.inputs["resourceInfo"], undo)
    try:
        return {"ipAllocations": [allocator.allocate(allocation) for allocation in self.inputs["ipAllocations"]]}
    except Exception:
        undo.run()
        raise
