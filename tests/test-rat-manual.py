#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Run u60-ctl's manual network/RAT logic with simulated modem responses."""
from pathlib import Path
import subprocess

src = (Path(__file__).resolve().parents[1] / 'rootfs-overlay/usr/bin/u60-ctl').read_text()


def section(first, last):
    pos = src.index(first)
    return src[pos:src.index(last, pos)]


fixture = r"""
let PLMN_SCAN_LOCK = 'scan', fs = { readlink: () => 'fixture', access: (path) => false };
let writes, replies, sel, swap, reads, fail;
let service = [], actions = [], saved;
fs.open = () => ({lock:() => true, close:() => null});
fs.mkdir = () => true;
fs.writefile = (path, data) => saved = json(data);
function serviceStop(cmd) { push(service, cmd); }
function spawn_detached(cmd) { push(service, cmd); }
function trigger_slow_refresh() {}
function setPlmnSelection(mode, plmn) { push(actions, [mode, plmn]); }

function plmnJob() { return {}; }
function simToken(slot) { return ++reads == swap ? 'other' : 'same'; }
function readNasMode() { return { ok:true, selection:sel, mode_mask:88 }; }
function sh(cmd) {
    if (cmd == '/usr/sbin/u60-sim current') return 'external';
    if (cmd == "/usr/sbin/u60-nas-ctl at 'AT+COPS=3,2'") return '{"ok":true,"response":"OK"}';
    if (cmd == "/usr/sbin/u60-nas-ctl at 'AT+COPS?'") {
        let row = shift(replies);
        return sprintf('%J', {ok:true, response:row ? 'AT+COPS?\n+COPS: ' + row + '\n\nOK' : 'ERROR'});
    }
    assert(index(cmd, "/usr/sbin/u60-nas-ctl 'set-mode") == 0, cmd);
    push(writes, substr(cmd, length('/usr/sbin/u60-nas-ctl ')));
    let first = length(writes) == 1;
    return sprintf('%J', {ok: !first || fail != 'write', mode_mask:first ? 16 : 88,
        selection: (first && fail == 'drift') ? 'auto' : sel});
}
"""
fixture += section('function safe_json(', 'function url_enc(')
fixture += section('function plmnAT(', 'function setPlmnSelection(')
fixture += section('function matchesSelection(', 'function decodeEfIccid(')
fixture += section('function changeMode(', 'function applyRatMode(')
fixture += section('function selectPlmn(', 'function csv_ensure_band(').replace("system(", "serviceStop(")
fixture += section('function applyRatMode(', 'function selectRatMode(')
fixture += r"""
function run(rows, selection, failure, change) {
    writes = []; reads = 0; replies = rows; sel = selection || 'manual';
    swap = change || 0; fail = failure || '';
    return applyRatMode('4g_only');
}
let lte = "'set-mode' '4g_only'", back = "'set-mode-mask' '88'";
let a = '1,2,"00101",7', b = '1, 2, "001002", 11';
let r = run(['1','1']);
assert(r.ok && r.plmn_pending && length(writes) == 1 && writes[0] == lte);
r = run(['1', a]);
assert(r.ok && !r.plmn_pending && writes[0] == lte);
r = run([a, '1']);
assert(r.ok && r.plmn_pending && writes[0] == lte + " 'manual' '001' '01'");
assert(run([b,b]).ok && writes[0] == lte + " 'manual' '001' '002'");
assert(run([], 'auto').ok && writes[0] == lte);
for (let bad in ['', '0', '2', '4', '10', '1,2,"1234"', '1,2,"12345', '1,0,"name"', '1x']) {
    r = run([bad]);
    assert(r.error == 'readback_failed' && !length(writes), bad);
}
for (let reason in ['write','drift','invalid']) {
    r = run(['1',''], 'manual', reason);
    assert(!r.ok && !r.restored && length(writes) == 2 && writes[1] == back, reason);
}
r = run([a,b,a]);
assert(!r.ok && r.restored && writes[1] == back + " 'manual' '001' '01'");
for (let change in [2,3]) {
    r = run(['1','1'], 'manual', '', change);
    assert(r.error == 'sim_changed' && length(writes) == change - 2);
}
function choose(rows, kind, selection) {
    actions = []; writes = []; service = []; reads = 0; swap = 0; fail = ''; saved = null;
    replies = rows; sel = selection || 'manual';
    return selectPlmn({slot:'external', mode:kind, plmn:kind == 'auto' ? '' : '00101', mcc:'001', mnc:'01'});
}
r = choose(['1','0','0'], 'auto');
assert(r.ok && !r.registered && saved.mode == 'auto' && length(actions) == 1 && actions[0][0] == 0);
r = choose(['1',a,a], 'manual');
assert(r.ok && r.registered && saved.mnc == '01' && length(actions) == 1 && actions[0][1] == '00101');
r = choose(['1','1'], 'auto');
assert(!r.ok && !r.restored && !saved && length(actions) == 1 && !length(writes));
r = choose([a,'1',a], 'auto');
assert(!r.ok && r.restored && length(actions) == 2 && actions[1][1] == '00101');
for (let bad in [['1','auto'], ['1,2,"1234"','manual'],['','manual']]) {
    r = choose([bad[0]], 'auto', bad[1]);
    assert(!r.ok && !length(actions) && !length(service));
}
print('PASS: explicit re-selection from no service, no blank rollback, known PLMN rollback, invalid state\n');
print('PASS: manual pending/registered, 2/3-digit MNC, auto, invalid replies, rollback, SIM swap\n');
"""
if __name__ == '__main__':
    subprocess.run(['ucode', '-'], input=fixture, text=True, check=True, timeout=10)
