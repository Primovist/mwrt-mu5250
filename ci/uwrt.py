"""Apply U-WRT display labels and restore startup links before building."""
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

edit('native-screen/src/bootsplash_main.c', [('"Mwrt"', '"U-WRT"')])
edit('native-screen/src/ui_main.c', [('"Mwrt"', '"U-WRT"'), ('Mwrt 25.12.6', 'U-WRT 25.12.6'), ('重启 Mwrt 系统', '重启 U-WRT 系统')])
edit('kernel-7.3.9/mk_openwrt_initramfs.py', [('启动 Mwrt 服务', '启动 U-WRT 服务')])
theme = overlay / 'usr/share/ucode/luci/template/themes/mwrt'
for filename in ['header.ut', 'sysauth.ut']:
    edit(theme / filename, [('· mwrt (', '· U-WRT ('), ('>mwrt<', '>U-WRT<')])
edit(theme / 'header.ut', [('title="mwrt ·', 'title="U-WRT ·')])
edit(overlay / 'www/u60/index.html', [('content="mwrt"', 'content="U-WRT"'), ('>mwrt ·', '>U-WRT ·'), ('>mwrt<', '>U-WRT<'), ('Mwrt 25.12.6', 'U-WRT 25.12.6')])
edit(overlay / 'www/u60/app.js', [("'mwrt · 飞行模式'", "'U-WRT · 飞行模式'"), ("|| 'mwrt')", "|| 'U-WRT')"), ('Mwrt 25.12.6', 'U-WRT 25.12.6')])
