"""Lowercase the mwrt display name and restore startup links before building."""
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
        for name, label in [('etc/hosts', b'mwrt.me'), ('etc/config/dhcp', b'/mwrt.me/'),
                            ('etc/config/system', b"hostname 'mwrt'"),
                            ('www/u60/index.html', b'mwrt')]:
            data = archive.extractfile('rootfs/' + name).read()
            if label not in data or b'u60.pro' in data:
                sys.exit('Unexpected management settings: ' + name)
    sys.exit(0)

for name in services:
    script = overlay / 'etc/init.d' / name
    script.chmod(0o755)
    for link in links(name):
        path = overlay / link
        if not path.is_symlink() and not path.exists():
            path.symlink_to('../init.d/' + name)

# Keep upstream SSIDs, repository links, protocol identifiers and code symbols.
import subprocess

brand = re.compile(rb'(?<![A-Za-z0-9_])Mwrt(?![A-Za-z0-9_-])')
paths = subprocess.check_output([
    'git', 'grep', '-Ilz', 'Mwrt', '--', 'boot-dual-slot', 'kernel-7.3.9',
    'native-screen/src', 'rootfs-overlay', 'scripts',
])
for raw in paths.rstrip(b'\0').split(b'\0'):
    path = Path(raw.decode())
    if path.is_symlink() or path == overlay / 'etc/shadow':
        continue
    data = path.read_bytes()
    updated = brand.sub(b'mwrt', data)
    if updated != data:
        path.write_bytes(updated)

# Render only the stock switch labels. Preserve the icon and existing geometry.
from PIL import ImageFont
assets = Path('native-screen/include/stock_hook_assets.h')
data = assets.read_text()
for key, label, size in [('BTN_TXT', '切换至 mwrt 系统', 18), ('TITLE', '正在切换至 mwrt', 18)]:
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
