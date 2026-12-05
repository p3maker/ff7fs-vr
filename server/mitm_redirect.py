"""mitmproxy addon: redirect FF7FS backend domains to local preservation server."""
from mitmproxy import http

TARGET_DOMAINS = (
    "ffviifs.com",
    "aws.ast.ent.ate.am",
)
LOCAL_HOST = "127.0.0.1"
LOCAL_PORT = 8080


class FF7FSRedirect:
    def request(self, flow: http.HTTPFlow) -> None:
        host = flow.request.pretty_host.lower()
        if any(host == d or host.endswith("." + d) for d in TARGET_DOMAINS):
            flow.request.headers["X-Original-Host"] = host
            flow.request.scheme = "http"
            flow.request.host = LOCAL_HOST
            flow.request.port = LOCAL_PORT


addons = [FF7FSRedirect()]
