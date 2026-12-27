import socket, time, webbrowser, sys

try:
    from zeroconf import Zeroconf, ServiceBrowser, ServiceListener
except ImportError:
    print("The 'zeroconf' package is not installed.")
    print("Run setup-client.bat once, then try start-client.bat again.")
    input("Press Enter to close.")
    sys.exit(1)


class Listener(ServiceListener):
    def __init__(self):
        self.url = None

    def add_service(self, zc, type, name):
        # Keep the FIRST server found; later answers must not replace it.
        if self.url:
            return
        info = zc.get_service_info(type, name)
        if not info or not info.addresses:
            return
        for raw in info.addresses:
            # IPv6 addresses are 16 bytes; only 4-byte IPv4 entries work here.
            if len(raw) != 4:
                continue
            try:
                ip = socket.inet_ntoa(raw)
            except (OSError, ValueError):
                continue
            self.url = f"http://{ip}:{info.port}"
            print("found", self.url)
            return


def discover_once(timeout_s=5):
    """One discovery attempt; returns the first server URL, or None."""
    zc = Zeroconf()
    listener = Listener()
    try:
        ServiceBrowser(zc, "_inventory._tcp.local.", listener)
        for _ in range(int(timeout_s * 10)):
            if listener.url:
                break
            time.sleep(0.1)
    finally:
        zc.close()
    return listener.url


url = discover_once()
if not url:
    print("No server found on the first try; retrying once...")
    url = discover_once()

if url:
    webbrowser.open(url)
    print("opened", url)
    sys.exit(0)

print("Inventory server not found on the network.")
print("Make sure the server machine has run server.bat option 4 and is on the same network.")
input("Press Enter to close.")
sys.exit(1)
