#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Regression tests for DHCP hostname persistence, ghost-STA filtering, per-client live rates, and H5 carrier unit."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HOTPLUG = ROOT / "rootfs-overlay/etc/hotplug.d/dhcp/90-u60-hostnames"
WIFI_MGR = ROOT / "rootfs-overlay/usr/sbin/u60-wifi-mgr"
MODEMD = ROOT / "rootfs-overlay/usr/sbin/u60-modemd"
U60_API = ROOT / "rootfs-overlay/www/cgi-bin/u60-api"
U60_CTL = ROOT / "rootfs-overlay/usr/bin/u60-ctl"
RPCD_ACL = ROOT / "rootfs-overlay/usr/share/rpcd/acl.d/luci-app-u60.json"
WIFI_JS = ROOT / "rootfs-overlay/www/luci-static/resources/view/u60/wifi.js"
ARGON_OV = ROOT / "rootfs-overlay/www/luci-static/resources/argon-overview.js"
CARBON_JS = ROOT / "rootfs-overlay/www/luci-static/carbon/carbon-dash.js"
H5_APP_JS = ROOT / "rootfs-overlay/www/u60/app.js"
IPA_WDI3 = ROOT / "kernel-7.3.9/ipa_wdi3_u60.c"
NS_STATE_H = ROOT / "native-screen/include/state.h"
NS_STATE_C = ROOT / "native-screen/src/state.c"
NS_UI_MAIN_C = ROOT / "native-screen/src/ui_main.c"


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

            # Multiple clients with identical hostnames connect; dnsmasq later fires update with empty HOSTNAME
            fire("add", "02:00:5E:10:00:01", "192.168.0.201", "Phone", "Phone")
            fire("add", "02:00:5E:10:00:02", "192.168.0.202", "Phone.lan", "Phone.lan")
            fire("update", "02:00:5e:10:00:01", "192.168.0.201", "", "")
            fire("add", "02:00:5e:10:00:03", "192.168.0.203", "*", "Phone")
            fire("add", "02:00:5e:10:00:04", "192.168.0.204", "Watch", "Watch")
            fire("add", "02:00:5e:10:00:05", "192.168.0.205", "Watch", "Watch")
            fire("update", "02:00:5e:10:00:04", "192.168.0.204", "*", "")
            # Reject bare IP literals as hostnames
            fire("add", "02:00:5e:10:00:99", "192.168.0.199", "192.168.0.199", "192.168.0.199")

            rows = {}
            for line in tmp_tsv.read_text().splitlines():
                parts = line.split("\t")
                rows[parts[0]] = (parts[1], parts[2])

            self.assertEqual(rows["02:00:5e:10:00:01"], ("Phone", "192.168.0.201"))
            self.assertEqual(rows["02:00:5e:10:00:02"], ("Phone", "192.168.0.202"))
            self.assertEqual(rows["02:00:5e:10:00:03"], ("Phone", "192.168.0.203"))
            self.assertEqual(rows["02:00:5e:10:00:04"], ("Watch", "192.168.0.204"))
            self.assertEqual(rows["02:00:5e:10:00:05"], ("Watch", "192.168.0.205"))
            self.assertNotIn("02:00:5e:10:00:99", rows)
            self.assertTrue(persist_tsv.exists())

    def test_wifi_mgr_ghost_filter_ssr_kick_and_per_client_rates(self):
        wm = WIFI_MGR.read_text()
        md = MODEMD.read_text()
        api = U60_API.read_text()
        wj = WIFI_JS.read_text()
        ao = ARGON_OV.read_text()
        cb = CARBON_JS.read_text()
        h5 = H5_APP_JS.read_text()
        ipa = IPA_WDI3.read_text()

        self.assertIn("function load_client_leases_and_names(scache)", wm)
        self.assertIn("function estimate_idle_sta_mbps(meta, band, if_width_mhz)", wm)
        self.assertIn("let need_query = !!net_if_need_query[net_if];", wm)
        self.assertNotIn("min(bw,", wm)

        # Orphaned hostapd MLD partner-link stubs lacking kernel driver stats must be verified & reaped
        self.assertIn("if (!ic._has_drv_stats && !(ic.mac in pmap))", wm)
        self.assertIn("function handle_ath12k_ssr_gen_if_needed()", wm)
        self.assertIn("function enrich_clients_realtime_rates(res_obj)", wm)

        # Kernel exposes per-client HW offload + bridge SW counters via /proc/net/u60_client_stats
        self.assertIn('"u60_client_stats"', ipa)
        self.assertIn("U60_CNT_DL_SLOT_V4(", ipa)
        self.assertIn("u60_br_nf_pre_routing", ipa)
        self.assertIn("u60_br_nf_post_routing", ipa)

        # PC & H5 WebUIs render per-client live downlink & uplink speeds without '—' flicker
        acl = RPCD_ACL.read_text()
        ctl = U60_CTL.read_text()
        self.assertIn('"/proc/net/u60_client_stats": [ "read" ]', acl)
        self.assertIn('"/proc/[0-9]*/net/u60_client_stats": [ "read" ]', acl)
        self.assertIn("let client_stats = fs.readfile('/proc/net/u60_client_stats')", ctl)
        self.assertIn("(txR > 0 && rxR > 0) ? (txR + ' / ' + rxR + ' Mbps')", wj)
        self.assertIn("实时速率 (下行 / 上行)", wj)
        self.assertIn("deviceTraffic: () => getDashMetrics()", ao)
        self.assertIn("parseU60ClientStats(m.client_stats, u60Cache)", ao)
        self.assertIn("view.clients.rateNodes.set(macKey", cb)
        self.assertIn("this.lastResult = continuous ? res : null;", cb)
        self.assertIn("function read_client_stats_live()", api)
        self.assertIn("function updateClientRatesFromState(st)", h5)

        # H5 home carrier bandwidth uses compact 'M' unit without 'hz' overflow
        self.assertIn("const bwHtml = bwNum ? (esc(String(bwNum)) + 'M') : '-';", h5)
        self.assertNotIn("ca-bw-hz", h5)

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
                "1798847984 02:00:5e:10:00:01 192.168.0.201 * 01:02:00:5e:10:00:01\n"
                "1798849842 02:00:5e:10:00:02 192.168.0.202 Phone 01:02:00:5e:10:00:02\n"
            )
            uc = (
                "import * as fs from 'fs';\n"
                "let uci = { cursor: function() { return { load: function(){}, foreach: function(){} }; } };\n"
                "function sh(c) { return 'daemon.info dnsmasq-dhcp[1]: DHCPACK(br-lan) 192.168.0.201 02:00:5e:10:00:01 Phone\\n'; }\n"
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
            self.assertEqual(res["ls"]["02:00:5e:10:00:01"]["hostname"], "Phone")
            self.assertEqual(res["ls"]["02:00:5e:10:00:02"]["hostname"], "Phone")
            self.assertAlmostEqual(res["est"], 21.7, places=1)

    def test_native_screen_live_wan_and_per_client_rates(self):
        sh_txt = NS_STATE_H.read_text()
        sc_txt = NS_STATE_C.read_text()
        ui_txt = NS_UI_MAIN_C.read_text()

        self.assertIn("long down_bps;", sh_txt)
        self.assertIn("long up_bps;", sh_txt)
        self.assertIn('CLIENT_STATS_PROC    "/proc/net/u60_client_stats"', sc_txt)
        self.assertIn("static int sample_live_wan_bps(u60_state_t *s, uint32_t now_ms)", sc_txt)
        self.assertIn("static int sample_live_client_bps(u60_state_t *s)", sc_txt)
        self.assertIn("static const u60_client_t *pick_preview_client(const u60_state_t *s)", ui_txt)
        self.assertIn("fmt_speed_parts(cl->down_bps, s->unit_mb_s,", ui_txt)
        self.assertIn("fmt_speed_parts(cl->up_bps, s->unit_mb_s,", ui_txt)
        self.assertIn('snprintf(rbuf, sizeof(rbuf), "协商 %d Mbps", dl_mbps);', ui_txt)

        if not shutil.which("cc"):
            return
        a = sc_txt.index("static int read_file_buf(")
        b = sc_txt.index("static void push_hist(")
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            p_cli = td / "client_stats"
            p_wdi = td / "wdi3_stats"
            net_stats = td / "net/rmnet_data0/statistics"
            net_stats.mkdir(parents=True)
            p_rx = net_stats / "rx_bytes"
            p_tx = net_stats / "tx_bytes"
            p_st = td / "state.json"
            p_env = td / "wan.env"
            p_ipa = td / "rmnet_ipa0"
            p_ipa.write_text("1\n")
            p_env.write_text("iface=rmnet_data0\n")
            p_st.write_text("{}\n")

            snippet = (
                sc_txt[a:b]
                .replace('"/proc/net/u60_client_stats"', f'"{p_cli}"')
                .replace('"/sys/kernel/debug/ipa_client_stats"', f'"{td / "no_dbg_cli"}"')
                .replace('"/sys/class/net/rmnet_ipa0"', f'"{p_ipa}"')
                .replace('"/sys/kernel/debug/ipa_wdi3_stats"', f'"{p_wdi}"')
                .replace('"/tmp/u60-5g-wan.env"', f'"{p_env}"')
                .replace('"/sys/class/net/%s/statistics/', f'"{td}/net/%s/statistics/')
                .replace("STATE_PATH", f'"{p_st}"')
            )
            harness = (
                '#include <ctype.h>\n#include <stdint.h>\n#include <stdio.h>\n'
                '#include <stdlib.h>\n#include <string.h>\n#include <sys/stat.h>\n'
                '#include <time.h>\n#include <unistd.h>\n'
                '#ifdef __APPLE__\n#define st_mtim st_mtimespec\n#endif\n'
                f'#include "{NS_STATE_H}"\n'
                + snippet +
                """
int main(void) {
    u60_state_t s;
    memset(&s, 0, sizeof(s));
    s.data_enabled = 1;
    s.wan_up = 1;
    s.client_n = 2;
    snprintf(s.clients[0].mac, sizeof(s.clients[0].mac), "02:11:22:33:44:AA");
    snprintf(s.clients[1].mac, sizeof(s.clients[1].mac), "02:11:22:33:44:bb");

    FILE *f;
    f = fopen(\"""" + str(p_rx) + """\", "w"); fprintf(f, "100000\\n"); fclose(f);
    f = fopen(\"""" + str(p_tx) + """\", "w"); fprintf(f, "50000\\n"); fclose(f);
    f = fopen(\"""" + str(p_wdi) + """\", "w");
    fprintf(f, "hw_fnr_ul_v4_offload: pkts=10 bytes=1000 (total_pkts=100 total_bytes=200000)\\n"
               "hw_fnr_dl_v6_offload: pkts=20 bytes=400000\\n");
    fclose(f);
    f = fopen(\"""" + str(p_cli) + """\", "w");
    fprintf(f, "mono_ms 10000\\n02:11:22:33:44:aa 1000000 500000 900000 400000 100000 100000\\n"
               "02:11:22:33:44:bb 2000 1000 0 0 2000 1000\\n");
    fclose(f);

    sample_live_wan_bps(&s, 10000);
    sample_live_client_bps(&s);

    /* +1000 ms: WAN DL +1,250,000 B (10 Mbps), WAN UL +250,000 B (2 Mbps); Client 0 DL +1,000,000 B (8 Mbps), UL +125,000 B (1 Mbps) */
    f = fopen(\"""" + str(p_rx) + """\", "w"); fprintf(f, "350000\\n"); fclose(f);
    f = fopen(\"""" + str(p_tx) + """\", "w"); fprintf(f, "100000\\n"); fclose(f);
    f = fopen(\"""" + str(p_wdi) + """\", "w");
    fprintf(f, "hw_fnr_ul_v4_offload: pkts=20 bytes=2000 (total_pkts=200 total_bytes=400000)\\n"
               "hw_fnr_dl_v6_offload: pkts=40 bytes=1400000\\n");
    fclose(f);
    f = fopen(\"""" + str(p_cli) + """\", "w");
    fprintf(f, "mono_ms 11000\\n02:11:22:33:44:aa 2000000 625000 1900000 525000 100000 100000\\n"
               "02:11:22:33:44:bb 3000 1500 0 0 3000 1500\\n");
    fclose(f);

    sample_live_wan_bps(&s, 11000);
    sample_live_client_bps(&s);
    printf("T1:%ld,%ld,%ld,%ld,%ld,%ld\\n",
           s.rx_bps, s.tx_bps,
           s.clients[0].down_bps, s.clients[0].up_bps,
           s.clients[1].down_bps, s.clients[1].up_bps);

    /* Sub-350ms force_poll (+50ms) must preserve cached live rates without zeroing */
    s.rx_bps = 0; s.tx_bps = 0; s.clients[0].down_bps = 0; s.clients[0].up_bps = 0;
    sample_live_wan_bps(&s, 11050);
    sample_live_client_bps(&s);
    printf("T2:%ld,%ld,%ld,%ld\\n", s.rx_bps, s.tx_bps, s.clients[0].down_bps, s.clients[0].up_bps);

    /* Post-sleep wake (+60,000ms gap) must reset baseline cleanly without bogus multi-second burst */
    f = fopen(\"""" + str(p_cli) + """\", "w");
    fprintf(f, "mono_ms 71000\\n02:11:22:33:44:aa 9000000 2625000 8900000 2525000 100000 100000\\n");
    fclose(f);
    sample_live_client_bps(&s);
    printf("T3:%ld,%ld\\n", s.clients[0].down_bps, s.clients[0].up_bps);
    return 0;
}
"""
            )
            cfile = td / "harness.c"
            bfile = td / "harness"
            cfile.write_text(harness)
            subprocess.run(["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Wno-unused-function", str(cfile), "-o", str(bfile)], check=True)
            out = subprocess.check_output([str(bfile)], text=True).strip().splitlines()
            self.assertEqual(out[0], "T1:10000000,2000000,8000000,1000000,8000,4000")
            self.assertEqual(out[1], "T2:10000000,2000000,8000000,1000000")
            self.assertEqual(out[2], "T3:0,0")

    def test_carbon_device_rates_never_flickers_dash_on_early_or_duplicate_sample(self):
        if not shutil.which("node"):
            return
        cb = CARBON_JS.read_text()
        a = cb.index("const MAC_RE =")
        b = cb.index("C.parseArp =")
        js = (
            "const C = {};\n"
            + cb[a:b] +
            """
const dr = new C.DeviceRates();
const mk = (ms, rx, tx) => ({
    source: 'u60_hw', interval: 2, mono_ms: ms,
    columns: ['mac', 'rx_bytes', 'tx_bytes'],
    data: [['02:11:22:33:44:aa', rx, tx]]
});
const r0 = dr.update(mk(10000, 1000, 500), 10000);
if (r0.seconds !== null) throw new Error('r0 should wait for baseline');
const r1 = dr.update(mk(12000, 5000, 2500), 12000);
if (r1.seconds !== 2 || r1.rates.get('02:11:22:33:44:aa').down !== 2000)
    throw new Error('r1 expected 2000 B/s: ' + JSON.stringify(r1));
// Duplicate cached mono_ms (dt = 0) and early jitter sample (dt = 1.1s < 1.3s) MUST hold lastResult without flashing null!
const rDup = dr.update(mk(12000, 5000, 2500), 13000);
if (rDup.seconds === null || rDup.rates.get('02:11:22:33:44:aa').down !== 2000)
    throw new Error('rDup flashed null!');
const rEarly = dr.update(mk(13100, 7200, 3600), 13100);
if (rEarly.seconds === null || rEarly.rates.get('02:11:22:33:44:aa').down !== 2000)
    throw new Error('rEarly flashed null!');
// Next normal sample (mono_ms = 14000, dt = 2.0s from preserved 12000 baseline!) computes clean delta
const r2 = dr.update(mk(14000, 11000, 4500), 14000);
if (r2.seconds !== 2 || r2.rates.get('02:11:22:33:44:aa').down !== 3000)
    throw new Error('r2 expected 3000 B/s from preserved baseline: ' + r2.seconds);
console.log('DEVICE_RATES_NO_FLICKER_OK');
"""
        )
        out = subprocess.check_output(["node", "-e", js], text=True).strip()
        self.assertEqual(out, "DEVICE_RATES_NO_FLICKER_OK")


if __name__ == "__main__":
    unittest.main()
