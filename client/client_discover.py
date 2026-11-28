import socket, time, webbrowser, sys
from zeroconf import Zeroconf, ServiceBrowser, ServiceListener

class Listener(ServiceListener):
    def __init__(self):
        self.url = None
    def add_service(self, zc, type, name):
        info = zc.get_service_info(type, name)
        if info and info.addresses:
            ip = socket.inet_ntoa(info.addresses[0])
            self.url = f"http://{ip}:{info.port}"
            print("found", self.url)

z = Zeroconf()
l = Listener()
ServiceBrowser(z, "_inventory._tcp.local.", l)
# wait up to 5s for discovery
for _ in range(50):
    if l.url:
        break
    time.sleep(0.1)
z.close()

if l.url:
    webbrowser.open(l.url)
    print("opened", l.url)
    sys.exit(0)
else:
    print("Inventory server not found on the network.")
    print("Make sure the server machine has run server.bat option 4 and is on the same network.")
    input("Press Enter to close.")
    sys.exit(1)
