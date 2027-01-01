#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Regression tests for duplicate DHCP hostname persistence and Wi-Fi/WAN rate recognition."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HOTPLUG = ROOT / "rootfs-overlay/etc/hotplug.d/dhcp/90-u60-hostnames"
WIFI_MGR = ROOT / "rootfs-overlay/usr/sbin/u60-wifi-mgr"
MODEMD = ROOT / "rootfs-overlay/usr/sbin/u60-modemd"
WIFI_JS = ROOT / "rootfs-overlay/www/luci-static/resources/view/u60/wifi.js"


class TestClientHostnamesAndRates(unittest.TestCase):
    def test_hotplug_preserves_duplicate_hostnames_and_sourcing(self):
        script_src = HOTPLUG.read_text()
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            tmp_tsv = tpath / "u60-dhcp-names.tsv"
            persist_dir = tpath / "state"
            persist_dir.mkdir()
            persist_tsv = persist_dir / "dhcp-hostnames.tsv"

            patched = (
                script_src
                .replace("/tmp/u60-dhcp-names.tsv", str(tmp_tsv))
                .replace("/data/openwrt-custom/state/dhcp-hostnames.tsv", str(persist_tsv))
                .replace('"/data/openwrt-custom/state"', f'"{persist_dir}"')
            )
            hp_file = tpath / "90-u60-hostnames"
            hp_file.write_text(patched)

            def fire(action, mac, ip, host="", supplied=""):
                cmd = f'. "{hp_file}"; echo AFTER_SOURCE_OK'
                env = {
                    "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                    "ACTION": action,
                    "MACADDR": mac,
                    "IPADDR": ip,
                    "HOSTNAME": host,
                    "DNSMASQ_SUPPLIED_HOSTNAME": supplied,
                }
                res = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True, env=env, check=True)
                self.assertIn("AFTER_SOURCE_OK", res.stdout)

            # 4 iPhones and 2 Watches connect; dnsmasq later fires update with empty HOSTNAME on older leases
            fire("add", "D6:2B:84:E7:71:A5", "192.168.0.202", "iPhone", "iPhone")
            fire("add", "46:36:9F:55:F0:A0", "192.168.0.158", "iPhone.lan", "iPhone.lan")
            fire("update", "d6:2b:84:e7:71:a5", "192.168.0.202", "", "")
            fire("add", "5e:95:f1:be:d7:e6", "192.168.0.237", "*", "iPhone")
            fire("add", "4a:a7:51:00:27:6c", "192.168.0.205", "Watch", "Watch")
            fire("add", "c6:f2:9a:51:b9:c5", "192.168.0.175", "Watch", "Watch")
            fire("update", "4a:a7:51:00:27:6c", "192.168.0.205", "*", "")
            # Reject bare IP literals as hostnames
            fire("add", "02:11:22:33:44:55", "192.168.0.199", "192.168.0.199", "192.168.0.199")

            rows = {}
            for line in tmp_tsv.read_text().splitlines():
                parts = line.split("\t")
                rows[parts[0]] = (parts[1], parts[2])

            self.assertEqual(rows["d6:2b:84:e7:71:a5"], ("iPhone", "192.168.0.202"))
            self.assertEqual(rows["46:36:9f:55:f0:a0"], ("iPhone", "192.168.0.158"))
            self.assertEqual(rows["5e:95:f1:be:d7:e6"], ("iPhone", "192.168.0.237"))
            self.assertEqual(rows["4a:a7:51:00:27:6c"], ("Watch", "192.168.0.205"))
            self.assertEqual(rows["c6:f2:9a:51:b9:c5"], ("Watch", "192.168.0.175"))
            self.assertNotIn("02:11:22:33:44:55", rows)
            self.assertTrue(persist_tsv.exists())

    def test_wifi_mgr_modemd_and_webui_invariants(self):
        wm = WIFI_MGR.read_text()
        md = MODEMD.read_text()
        wj = WIFI_JS.read_text()

        self.assertIn("function load_client_leases_and_names(scache)", wm)
        self.assertIn("function estimate_idle_sta_mbps(meta, band, if_width_mhz)", wm)
        self.assertIn("let need_query = !!net_if_need_query[net_if];", wm)
        self.assertNotIn("min(bw,", wm)

        # WDI3 hardware RX offload omits mac80211 rx_mbps (0); LuCI must not render 'xxxx / 0 Mbps'
        self.assertIn("(txR > 0 && rxR > 0) ? (txR + ' / ' + rxR + ' Mbps')", wj)

        # Modemd must sample WDI3 debugfs counters synchronously with sw_rx_b and separate dt_hw_s
        self.assertIn("let ipa_st = poll_ipa_accel_state(wan_if, ui_active, mono_s, t_ms);", md)
        self.assertIn("let dt_hw_s = (hw_ms - prev_hw_ms) / 1000.0;", md)

    def test_ucode_runtime_if_available(self):
        if not shutil.which("ucode"):
            return
        wm = WIFI_MGR.read_text()
        a = wm.index("const DHCP_NAMES_TMP")
        b = wm.index("function resolve_hapd_cli()")
        helper_src = wm[a:b]

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "leases").write_text(
                "1798847984 d6:2b:84:e7:71:a5 192.168.0.202 * 01:d6:2b:84:e7:71:a5\n"
                "1798849842 46:36:9f:55:f0:a0 192.168.0.158 iPhone 01:46:36:9f:55:f0:a0\n"
            )
            uc = (
                "import * as fs from 'fs';\n"
                "let uci = { cursor: function() { return { load: function(){}, foreach: function(){} }; } };\n"
                "function sh(c) { return 'daemon.info dnsmasq-dhcp[1]: DHCPACK(br-lan) 192.168.0.202 d6:2b:84:e7:71:a5 iPhone\\n'; }\n"
                + helper_src
                    .replace("/tmp/.u60-dhcp-names.seeded", "./seeded.flag")
                    .replace("/tmp/u60-dhcp-names.tsv", "./names.tsv")
                    .replace("/data/openwrt-custom/state/dhcp-hostnames.tsv", "./persist.tsv")
                    .replace("/data/openwrt-custom/state", ".")
                    .replace("/tmp/dhcp.leases", "./leases")
                    .replace("/tmp/odhcpd.leases", "./odhcpd")
                    .replace("/etc/ethers", "./ethers")
                + "\nlet ls = load_client_leases_and_names({});\n"
                "let est = estimate_idle_sta_mbps({ flags: '[AUTH][ASSOC][HT]', ht_caps: 0xc12c, ht_mcs: 'ff000000', signal_dbm: -81, got_sig: true }, '2.4G', 40);\n"
                "print(sprintf('%J\\n', { ls, est }));\n"
            )
            (d / "run.uc").write_text(uc)
            out = subprocess.check_output(["ucode", "run.uc"], cwd=d, text=True, timeout=5)
            import json
            res = json.loads(out)
            self.assertEqual(res["ls"]["d6:2b:84:e7:71:a5"]["hostname"], "iPhone")
            self.assertEqual(res["ls"]["46:36:9f:55:f0:a0"]["hostname"], "iPhone")
            self.assertAlmostEqual(res["est"], 21.7, places=1)


if __name__ == "__main__":
    unittest.main()
