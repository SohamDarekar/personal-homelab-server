import os, re, shutil, subprocess, unittest

import harness  # noqa: F401  (puts the repo root on sys.path)

SHELL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "stack", "landing", "site", "js", "shell.js")


def app_url(host, ports, port, path=""):
    """appURL from shell.js, run in node with the page at host and dashboard.app_ports set to ports."""
    src = open(SHELL).read()
    fn = re.search(r"^const appURL = .*?\};$", src, re.S | re.M).group(0)
    js = f"const HOST = {host!r}; const CFG = {{ layout: {{ app_ports: {ports!r} }} }};\n{fn}\nprocess.stdout.write(appURL({port!r}, {path!r}));"
    return subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class AppURL(unittest.TestCase):
    def test_no_mapping_opens_the_port_on_this_host(self):
        self.assertEqual(app_url("192.168.1.20", {}, 8081), "http://192.168.1.20:8081")

    def test_a_number_opens_the_tailscale_https_port_on_this_host(self):
        self.assertEqual(app_url("myserver.tailnet-name.ts.net", {"8081": 3128}, 8081, "/x"), "https://myserver.tailnet-name.ts.net:3128/x")
        self.assertEqual(app_url("myserver.tailnet-name.ts.net", {"8081": "3128"}, 8081), "https://myserver.tailnet-name.ts.net:3128")

    def test_a_full_address_is_used_as_it_is_whatever_the_page_host(self):
        ports = {"8081": "https://ai.example.com/", "3000": 3129}
        for host in ("dash.example.com", "myserver.tailnet-name.ts.net"):
            self.assertEqual(app_url(host, ports, 8081), "https://ai.example.com")
            self.assertEqual(app_url(host, ports, 8081, "/alerts"), "https://ai.example.com/alerts")
            self.assertEqual(app_url(host, ports, 3000), f"https://{host}:3129")  # numbers next to it are unchanged


if __name__ == "__main__":
    unittest.main()
