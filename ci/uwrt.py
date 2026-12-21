"""Apply U60 Pro display labels and restore startup links before building."""
from pathlib import Path
import re
import sys
import tarfile

overlay = Path('rootfs-overlay')
services = ['boot', 'u60-screen', 'u60-wifi', 'u60-modemd', 'u60-5g', 'u60-ncm-ready']

def links(name):
    script = overlay / 'etc/init.d' / name
    data = script.read_text()
    for key, prefix in [('START', 'S'), ('STOP', 'K')]:
        match = re.search(r'^' + key + r'=(\d+)', data, re.M)
        if match:
            yield 'etc/rc.d/' + prefix + match[1].zfill(2) + name

if len(sys.argv) > 1:
    with tarfile.open(sys.argv[1]) as archive:
        for name in services:
            target = 'rootfs/etc/init.d/' + name
            if not archive.getmember(target).mode & 0o111:
                sys.exit('Not executable: ' + target)
            for link in links(name):
                member = archive.getmember('rootfs/' + link)
                if not member.issym() or member.linkname not in ('../init.d/' + name, '/etc/init.d/' + name):
                    sys.exit('Invalid service link: ' + link)
                print(link, member.linkname)
        for name, label in [('etc/hosts', b'u60.pro'), ('etc/config/dhcp', b'/u60.pro/'),
                            ('www/u60/index.html', b'U60 Pro'), ('www/u60/manifest.webmanifest', b'U60 Pro')]:
            data = archive.extractfile('rootfs/' + name).read()
            if label not in data or b'mwrt.me' in data or b'U-WRT' in data:
                sys.exit('Unexpected management settings: ' + name)
    sys.exit(0)

for name in services:
    script = overlay / 'etc/init.d' / name
    script.chmod(0o755)
    for link in links(name):
        path = overlay / link
        if not path.is_symlink() and not path.exists():
            path.symlink_to('../init.d/' + name)

def edit(path, pairs):
    path = Path(path)
    text = path.read_text()
    for old, new in pairs:
        if old not in text:
            sys.exit(f'Missing label in {path}: {old}')
        text = text.replace(old, new)
    path.write_text(text)

edit('native-screen/src/bootsplash_main.c', [
    ('"Mwrt"', '"U60 Pro"'), ('U60 Pro  ·  5G VoNR', '5G VoNR')])
edit('native-screen/src/ui_main.c', [
    ('"Mwrt"', '"U60 Pro"'), ('Mwrt 25.12.6 · 内核', 'OpenWrt 25.12.6 · Linux'),
    ('重启 Mwrt 系统', '重启系统'), ('mwrt.me', 'u60.pro')])
edit('kernel-7.3.9/mk_openwrt_initramfs.py', [('启动 Mwrt 服务', '启动系统服务')])
theme = overlay / 'usr/share/ucode/luci/template/themes/mwrt'
edit(theme / 'header.ut', [
    ('· mwrt (U60 Pro)', '· U60 Pro'), ('>mwrt<', '>U60 Pro<'),
    ('title="mwrt · ZTE U60 Pro"', 'title="U60 Pro"'),
    ('U60 Pro · {{ short_kernel }}', 'MU5250 · Linux {{ short_kernel }}')])
edit(theme / 'sysauth.ut', [
    ('登录 · mwrt (ZTE U60 Pro)', '登录 · U60 Pro'), ('>mwrt<', '>U60 Pro<'),
    ('ZTE U60 Pro (MU5250) · {{ raw_ver }} · {{ short_kernel }}', 'MU5250 · OpenWrt 25.12.6')])
edit(overlay / 'usr/share/ucode/luci/version.uc', [
    ('mwrt OpenWrt 25.12.6 (https://mwrt.me)', 'OpenWrt 25.12.6')])
mobile = overlay / 'www/u60'
edit(mobile / 'index.html', [
    ('content="mwrt"', 'content="U60 Pro"'), ('mwrt · ZTE U60 Pro 移动控制台', 'U60 Pro · 移动控制台'),
    ('>mwrt · U60 Pro<', '>U60 Pro<'), ('>mwrt<', '>U60 Pro<'),
    ('Mwrt 25.12.6 · 正在连接...', 'OpenWrt 25.12.6 · Linux 7.3.9'),
    ('ZTE U60 Pro (MU5250)', 'MU5250')])
edit(mobile / 'app.js', [
    ("'mwrt · 飞行模式'", "'U60 Pro · 飞行模式'"), ("|| 'mwrt')", "|| 'U60 Pro')"),
    ('Mwrt 25.12.6 (U60 Pro)', 'OpenWrt 25.12.6'), ('Mwrt 25.12.6', 'OpenWrt 25.12.6')])
edit(mobile / 'manifest.webmanifest', [
    ('mwrt · ZTE U60 Pro', 'U60 Pro'), ('"mwrt"', '"U60 Pro"'), ('mwrt (ZTE U60 Pro)', 'U60 Pro')])
for path in (mobile / 'index.html', mobile / 'app.js', theme / 'header.ut', theme / 'sysauth.ut'):
    data = path.read_text()
    data = re.sub(r'(?:<span[^>]*>[·|]</span>\s*)?<a [^>]*href="https://mwrt\.me"[^>]*>[^<]*</a>', '', data)
    data = data.replace('href="https://github.com/Jack-bin183/Mwrt-Mu5250"', 'href="https://github.com/Primovist/mwrt-mu5250"')
    path.write_text(data.replace('title="GitHub: Jack-bin183/Mwrt-Mu5250"', 'title="GitHub: Primovist/mwrt-mu5250"'))

edit(overlay / 'etc/config/system', [("option hostname 'Mwrt'", "option hostname 'U60-Pro'")])
for path in (overlay / 'etc/hosts', overlay / 'etc/config/dhcp'):
    edit(path, [('mwrt.me', 'u60.pro')])

# Keep the UCI section identifier stable for upgrades.
installer = Path('boot-dual-slot/u60-install.sh.in')
edit(installer, [('mwrt.me', 'u60.pro'), (r'mwrt\.me$/d', r'mwrt\.me$/d; /[[:space:]]u60\.pro$/d'),
    ('set dhcp.mwrt_domain=domain', """set system.@system[0].hostname='U60-Pro'
commit system
set dhcp.mwrt_domain=domain"""),
    ("del_list dhcp.@dnsmasq[0].address='/u60.pro/192.168.0.1'", """del_list dhcp.@dnsmasq[0].address='/mwrt.me/192.168.0.1'
del_list dhcp.@dnsmasq[0].address='/mwrt.me/$LAN_IPV4'
del_list dhcp.@dnsmasq[0].address='/u60.pro/192.168.0.1'""")])

# Render only the stock switch labels. Preserve the icon and existing geometry.
from PIL import ImageFont
assets = Path('native-screen/include/stock_hook_assets.h')
data = assets.read_text()
for key, label, size in [('BTN_TXT', '切换至 OpenWrt', 18), ('TITLE', '正在切换至 OpenWrt', 18)]:
    font = ImageFont.truetype('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc', size, index=2)
    mask = font.getmask(label, mode='L')
    w, h = mask.size
    assert 0 < w <= 190 and 0 < h <= 30
    prefix = 'SH_' + key
    values = list(map(str, mask))
    rows = ',\n'.join(','.join(values[i:i+24]) for i in range(0, len(values), 24))
    block = f'#define {prefix}_W {w}\n#define {prefix}_H {h}\nstatic const uint8_t {prefix}_ALPHA[{w*h}] = {{\n{rows}\n}};'
    data, count = re.subn(r'#define ' + prefix + r'_W \d+.*?};', lambda _: block, data, flags=re.S)
    assert count == 1
assets.write_text(data)
