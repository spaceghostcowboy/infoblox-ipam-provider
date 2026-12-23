"""Runs inside Linux: unpacks each built action, imports it, and validates an endpoint over real HTTPS.

docker run --rm --platform linux/amd64 -v "$PWD:/w:ro" python:3.10-slim python /w/scripts/linux_check.py"""
import glob
import json
import os
import subprocess
import sys
import tempfile
import zipfile

SERVER = r'''
import http.server, json, ssl, sys
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        names = ["VMware resource ID", "VMware NIC index"]
        data = [{"name": n, "type": "STRING"} for n in names] if "extensibleattributedef" in self.path else []
        body = json.dumps(data).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
s = http.server.HTTPServer(("127.0.0.1", 443), H)
c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); c.load_cert_chain(sys.argv[1], sys.argv[2])
s.socket = c.wrap_socket(s.socket, server_side=True); print("ready", flush=True); s.serve_forever()
'''
CLIENT = r'''
import json, sys
import source
class Context:
    def request(self, *a): return {"status": 200, "content": json.dumps({"privateKeyId": "u", "privateKey": "p"})}
def call(**extra):
    return source.handler(Context(), {"authCredentialsLink": "/x", "endpointProperties": {"hostName": "localhost", "properties": "[]", **extra}})
first = call()
assert first["error"]["errorCode"] == "3002", first
cert = first["certificateInfo"]["certificate"]
assert "BEGIN CERTIFICATE" in cert
assert call(certificate=cert)["statusCode"] == "200"
print("ok   untrusted certificate is offered, and accepted afterwards")
'''

work = tempfile.mkdtemp()
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in sorted(glob.glob(root + "/build/bundle/*.zip")):
    name = os.path.basename(path)[:-4]
    zipfile.ZipFile(path).extractall(f"{work}/{name}")
    subprocess.run([sys.executable, "-c", "import source, requests; assert callable(source.handler)"], cwd=f"{work}/{name}", check=True)
    print("ok  ", name)
subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost", "-addext",
                "subjectAltName=DNS:localhost", "-keyout", work + "/k", "-out", work + "/c"], check=True, stderr=subprocess.DEVNULL)
server = subprocess.Popen([sys.executable, "-c", SERVER, work + "/c", work + "/k"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
try:
    server.stdout.readline()
    subprocess.run([sys.executable, "-c", CLIENT], cwd=work + "/validate_endpoint", check=True)
finally:
    server.kill()
