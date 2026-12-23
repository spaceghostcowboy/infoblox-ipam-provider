from nios.config import Settings
from nios.networks import collect_ranges
from vra_ipam_utils.ipam import IPAM


def handler(context, inputs):
    IPAM.do_get_ip_ranges = do_get_ip_ranges
    return IPAM(context, inputs).get_ip_ranges()


def do_get_ip_ranges(self, auth_credentials, cert):
    settings, paging = Settings(self.inputs), self.inputs["pagingAndSorting"]
    results, next_page = collect_ranges(settings.connect(auth_credentials, cert), settings, paging.get("pageToken"),
                            min(int(paging.get("maxResults") or 1000), 1000))
    return {"ipRanges": results, **({"nextPageToken": next_page} if next_page else {})}
