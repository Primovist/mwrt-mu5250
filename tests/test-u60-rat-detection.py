from pathlib import Path
import subprocess
import sys

SRC = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / 'rootfs-overlay/usr/sbin/u60-modemd'

class RatDetectionTest:
    def test_rat_evidence(self):
        text = SRC.read_text()

        def section(start, stop):
            pos = text.index(start)
            return text[pos:text.index(stop, pos)]

        # Run the external-SIM parser, RAT decision and numeric RSRP selection.
        # No QMI I/O, carrier cache or handover state is needed for these cases.
        script = r"""function detect(sig, srv, rfb, mode) {
            let cached_slow = { mode_pref: mode }, m;
            let carriers = match(rfb, /Radio Interface:\s*'5gnr'/) ? [{rat:'5gnr'}] : [];
            let is_int_sim = false, raw_reg = true, loc = '';
""" + section('let rsrp = -110,', 'if (is_int_sim) {') + """
        if (!is_int_sim) {
""" + section('srv_has_5g = (index(srv,', 'srv_has_lte = (index(srv,') + """
        """ + next(line for line in text.splitlines() if 'srv_has_lte = (index(srv,' in line) + """
""" + section('let s5_raw = split(sig,', 'let holding_grace = false;') + """
""" + section('if (has_5g) {\n\t\tif (nr_rsrp', '// Preserve previous valid RF metrics') + """
            return [!!has_5g, !!has_lte, got_target_sig ? rsrp : null];
        }
        let lte = "[0]: 'lte'";
        let empty = "LTE:\\nRSRP: '-84 dBm'\\n5G:\\nRSRP: 'n/a'";
        let nsa = "LTE:\\nRSRP: '-84 dBm'\\n5G:\\nRSRP: '-101 dBm'";
        for (let t in [[empty,lte,"",'auto',false,true], [nsa,lte,"",'4g_only',false,true],
                        [nsa,lte,"",'auto',true,true], [empty,lte,"Radio Interface: '5gnr'",'4g_only',true,true],
                        ["","[0]: '5gnr'","",'5g_sa',true,false], ["5G:\\nRSRP: '-32768 dBm'","","",'auto',false,false]]) {
            let r=detect(t[0],t[1],t[2],t[3]);
            if(r[0]!=t[4] || r[1]!=t[5]) die('unexpected RAT result');
            if(t[3]=='4g_only' && !t[4] && r[2] != -84) die('expected LTE measurement');
        }
"""
        subprocess.run(['ucode', '-'], input=script, text=True, check=True)

if __name__ == '__main__':
    RatDetectionTest().test_rat_evidence()
    print('6 RAT detection cases passed')
