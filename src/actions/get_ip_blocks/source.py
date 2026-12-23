from nios.config import Settings
from nios.networks import collect_blocks
from vra_ipam_utils.ipam import IPAM


def handler(context, inputs):
    IPAM.do_get_ip_blocks = do_get_ip_blocks
    return IPAM(context, inputs).get_ip_blocks()


def do_get_ip_blocks(self, auth_credentials, cert):
    settings, paging = Settings(self.inputs), self.inputs["pagingAndSorting"]
    results, next_page = collect_blocks(settings.connect(auth_credentials, cert), settings, paging.get("pageToken"),
                            min(int(paging.get("maxResults") or 1000), 1000))
    return {"ipBlocks": results, **({"nextPageToken": next_page} if next_page else {})}
