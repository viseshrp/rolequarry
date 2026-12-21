import http.client
import os
import ssl

ctx = ssl.create_default_context(cafile=os.environ.get("CERT_FILE", "/private/hub.crt"))
c = http.client.HTTPSConnection("127.0.0.1", 8443, context=ctx, timeout=6)
c.request("GET", "/health")
assert c.getresponse().status == 200
