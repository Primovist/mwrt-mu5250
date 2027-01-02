#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""
Regression unit test suite for Issue #88:
  - DWC3 flattened DT node (&usb) wires `usb-psy-name = "usb";`
  - Stage-1 initramfs & u60-usb-switch.sh advertise `MaxPower = 900` (clamped by
    Linux composite.c to 500 mA on USB 2.0 High-Speed and 896/900 mA on USB 3.x)
  - Compiles the actual C SDP VBUS draw state machine extracted directly from
    `kernel-7.3.9/mu5250_power.c` with `-Wall -Wextra -Werror` and verifies:
      1) USB 2.0 (500 mA) & USB 3.x (900 mA) SDP promotion, deduplication,
         firmware-reset recovery, suspend (2 mA -> 100 mA), UDC unbind (0 -> 100 mA),
         and cable unplug cleanup.
      2) Early-boot (before MPSS service_up) & hot-plug fast-enumeration races.
      3) Userspace sysfs peer-phone guard (100 mA cap & clean 500 mA restore).
      4) Strict zero-write isolation on all non-SDP supplies (DCP, QC3/HVDCP*,
         CDP 1.5A, Type-C 1.5A/3.0A, USB-PD, BrickID, FLOAT, OTG Powerbank).
"""

from pathlib import Path
import re
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
DTS_PATH = REPO / "kernel-7.3.9/sdx75-zte-mu5250.dts"
PWR_PATH = REPO / "kernel-7.3.9/mu5250_power.c"
INIT_PATH = REPO / "kernel-7.3.9/mk_openwrt_initramfs.py"
USBSW_PATH = REPO / "rootfs-overlay/usr/libexec/u60-usb-switch.sh"


def extract_between(src: str, start_marker: str, end_marker: str) -> str:
    i = src.index(start_marker)
    j = src.index(end_marker, i)
    return src[i:j]


class TestSdpVbusDraw(unittest.TestCase):
    def test_dts_usb_psy_name_and_gadget_maxpower(self):
        dts = DTS_PATH.read_text()
        m = re.search(r"&usb\s*\{([^}]*)\};", dts, re.S)
        self.assertIsNotNone(m, "&usb node missing in sdx75-zte-mu5250.dts")
        self.assertIn('usb-psy-name = "usb";', m.group(1))

        for p in (INIT_PATH, USBSW_PATH):
            txt = p.read_text()
            self.assertNotRegex(
                txt,
                r"echo\s+500\s+>\s+[^\n]*MaxPower",
                f"{p.name} still hardcodes 500 mA MaxPower",
            )
            self.assertRegex(
                txt,
                r"echo\s+900\s+>\s+[^\n]*MaxPower",
                f"{p.name} missing 900 mA MaxPower",
            )

    def test_mu5250_power_sdp_icl_state_machine_c(self):
        src = PWR_PATH.read_text()

        defs_block = extract_between(
            src,
            "/* USB & Dual SMB1394 properties (BC_USB_STATUS_GET/SET) */",
            "struct bc_set_notify_req {",
        )
        helpers_block = extract_between(
            src,
            "static bool mu5250_bc_is_pure_sdp(",
            "bool mu5250_usb_powerbank_active(",
        )
        sync_block = extract_between(
            src,
            "static void mu5250_bc_reset_sdp_icl_state(",
            "static void mu5250_bc_refresh_usb_fast(",
        )
        set_prop_block = extract_between(
            src,
            "static int mu5250_usb_set_prop(",
            "static int mu5250_usb_prop_writeable(",
        )

        c_harness = f"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint32_t u32;
typedef int32_t s32;

#define EINVAL 22
#define PF_WQ_WORKER 0x00000020U
#define BC_USB_STATUS_GET 0x32U
#define BC_USB_STATUS_SET 0x33U

#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) do {{ (x) = (v); }} while (0)
#define max(a, b) ((a) > (b) ? (a) : (b))
#define clamp(v, lo, hi) ((v) < (lo) ? (lo) : ((v) > (hi) ? (hi) : (v)))

enum power_supply_property {{
    POWER_SUPPLY_PROP_INPUT_CURRENT_LIMIT = 1,
}};

enum power_supply_usb_type {{
    POWER_SUPPLY_USB_TYPE_UNKNOWN = 0,
    POWER_SUPPLY_USB_TYPE_SDP = 1,
    POWER_SUPPLY_USB_TYPE_DCP = 2,
    POWER_SUPPLY_USB_TYPE_CDP = 3,
    POWER_SUPPLY_USB_TYPE_ACA = 4,
    POWER_SUPPLY_USB_TYPE_C = 5,
    POWER_SUPPLY_USB_TYPE_PD = 6,
    POWER_SUPPLY_USB_TYPE_PD_DRP = 7,
    POWER_SUPPLY_USB_TYPE_PD_PPS = 8,
    POWER_SUPPLY_USB_TYPE_APPLE_BRICK_ID = 9,
}};

union power_supply_propval {{
    int intval;
}};

struct mutex {{ int locked; }};
static void mutex_lock(struct mutex *m) {{ assert(!m->locked); m->locked = 1; }}
static void mutex_unlock(struct mutex *m) {{ assert(m->locked); m->locked = 0; }}

struct task_mock {{ unsigned int flags; }};
static struct task_mock g_current;
#define current (&g_current)

struct power_supply {{ void *drv; int changed_cnt; }};
static void *power_supply_get_drvdata(struct power_supply *psy) {{ return psy->drv; }}
static void power_supply_changed(struct power_supply *psy) {{ psy->changed_cnt++; }}
#define dev_info(dev, fmt, ...) do {{ (void)(dev); }} while (0)

{defs_block}

struct mu5250_bc_dev {{
    void *dev;
    struct power_supply *usb_psy;
    bool service_up;
    bool vbus_ready;
    bool charger_hiz_latched;
    u32 usb_online;
    u32 usb_volt_now;
    u32 usb_icl;
    u32 usb_type;
    u32 usb_real_type;
    unsigned long usb_prop_ts[24];
    struct mutex icl_lock;
    u32 gadget_vbus_draw_ua;
    u32 applied_sdp_icl_ua;
    u32 user_icl_cap_ua;
    bool gadget_vbus_seen;
}};

static bool g_vbus_present = true;
static bool g_powerbank_on = false;
static u32 g_hw_real_type = POWER_SUPPLY_USB_TYPE_SDP;
static u32 g_hw_adap_type = POWER_SUPPLY_USB_TYPE_SDP;
static u32 g_set_calls = 0;
static u32 g_last_set_icl = 0;
static u32 g_get_calls = 0;

static bool mu5250_usb_sink_vbus_present(void) {{ return g_vbus_present; }}
static bool mu5250_usb_powerbank_active(void) {{ return g_powerbank_on; }}

static int mu5250_bc_get_prop(struct mu5250_bc_dev *bc, u32 opcode, u32 prop)
{{
    assert(opcode == BC_USB_STATUS_GET);
    g_get_calls++;
    if (prop == USB_REAL_TYPE)
        bc->usb_real_type = g_hw_real_type;
    else if (prop == USB_ADAP_TYPE)
        bc->usb_type = g_hw_adap_type;
    else if (prop == USB_ONLINE)
        bc->usb_online = g_vbus_present ? 1 : 0;
    else if (prop == USB_VOLT_NOW)
        bc->usb_volt_now = g_vbus_present ? 5000000 : 0;
    return 0;
}}

static int mu5250_bc_set_prop(struct mu5250_bc_dev *bc, u32 opcode, u32 prop, u32 val)
{{
    (void)bc;
    assert(opcode == BC_USB_STATUS_SET);
    assert(prop == USB_INPUT_CURR_LIMIT);
    g_set_calls++;
    g_last_set_icl = val;
    return 0;
}}

{helpers_block}
{sync_block}
{set_prop_block}

static void call_dwc3_vbus_draw(struct power_supply *psy, int ma)
{{
    union power_supply_propval val = {{ .intval = ma * 1000 }};
    g_current.flags = PF_WQ_WORKER;
    assert(mu5250_usb_set_prop(psy, POWER_SUPPLY_PROP_INPUT_CURRENT_LIMIT, &val) == 0);
}}

static void call_user_sysfs_icl(struct power_supply *psy, int ua)
{{
    union power_supply_propval val = {{ .intval = ua }};
    g_current.flags = 0;
    assert(mu5250_usb_set_prop(psy, POWER_SUPPLY_PROP_INPUT_CURRENT_LIMIT, &val) == 0);
}}

int main(void)
{{
    struct mu5250_bc_dev bc;
    struct power_supply psy;

    /* 1. Full USB 2.0 & USB 3.x SDP lifecycle */
    memset(&bc, 0, sizeof(bc));
    memset(&psy, 0, sizeof(psy));
    psy.drv = &bc;
    bc.usb_psy = &psy;
    bc.service_up = true;
    bc.vbus_ready = true;
    bc.usb_real_type = POWER_SUPPLY_USB_TYPE_SDP;
    bc.usb_type = POWER_SUPPLY_USB_TYPE_SDP;
    bc.usb_icl = 100000;
    g_vbus_present = true;
    g_powerbank_on = false;
    g_set_calls = 0;

    /* Unconfigured 100 mA */
    call_dwc3_vbus_draw(&psy, 100);
    assert(bc.usb_icl == 100000);
    assert(g_set_calls == 1 && g_last_set_icl == 100000);

    /* USB 2.0 SET_CONFIGURATION -> 500 mA */
    call_dwc3_vbus_draw(&psy, 500);
    assert(bc.usb_icl == 500000);
    assert(g_set_calls == 2 && g_last_set_icl == 500000);

    /* Periodic poll deduplication -> 0 redundant GLINK writes */
    mu5250_bc_sync_sdp_icl(&bc, false);
    assert(g_set_calls == 2);

    /* If PMIC firmware drops ICL back to 100 mA while configured, next sync restores 500 mA */
    bc.usb_icl = 100000;
    mu5250_bc_sync_sdp_icl(&bc, false);
    assert(g_set_calls == 3 && g_last_set_icl == 500000 && bc.usb_icl == 500000);

    /* USB 3.x SuperSpeed SET_CONFIGURATION -> 900 mA */
    call_dwc3_vbus_draw(&psy, 900);
    assert(g_set_calls == 4 && g_last_set_icl == 900000 && bc.usb_icl == 900000);

    /* USB Bus Suspend (2 mA) -> withdraws 900 mA down to safe 100 mA floor (never 0 uA!) */
    call_dwc3_vbus_draw(&psy, 2);
    assert(g_set_calls == 5 && g_last_set_icl == 100000 && bc.usb_icl == 100000);

    /* Resume -> 500 mA */
    call_dwc3_vbus_draw(&psy, 500);
    assert(g_set_calls == 6 && g_last_set_icl == 500000);

    /* Gadget UDC unbind while still plugged in (0 mA) -> withdraws to 100 mA */
    call_dwc3_vbus_draw(&psy, 0);
    assert(g_set_calls == 7 && g_last_set_icl == 100000);

    /* Cable unplug -> full reset + late vbus_draw(0) no-op */
    g_vbus_present = false;
    mu5250_bc_reset_sdp_icl_state(&bc);
    call_dwc3_vbus_draw(&psy, 0);
    assert(!bc.gadget_vbus_seen && bc.applied_sdp_icl_ua == 0);
    assert(g_set_calls == 7);

    /* 2A. Early boot race: DWC3 enumerates at 3.3s before MPSS PMIC GLINK service_up at 6.9s */
    memset(&bc, 0, sizeof(bc));
    psy.drv = &bc;
    bc.usb_psy = &psy;
    bc.service_up = false;
    g_vbus_present = true;
    g_set_calls = 0;
    call_dwc3_vbus_draw(&psy, 500);
    assert(g_set_calls == 0 && bc.gadget_vbus_seen && bc.gadget_vbus_draw_ua == 500000);
    /* MPSS init_worker comes online and discovers SDP (100 mA default) */
    bc.service_up = true;
    bc.vbus_ready = true;
    bc.usb_real_type = POWER_SUPPLY_USB_TYPE_SDP;
    bc.usb_type = POWER_SUPPLY_USB_TYPE_UNKNOWN;
    bc.usb_icl = 100000;
    mu5250_bc_sync_sdp_icl(&bc, false);
    assert(g_set_calls == 1 && g_last_set_icl == 500000 && bc.usb_icl == 500000);

    /* 2B. Hot-plug fast-enumeration race: vbus_draw(500) arrives before vbus_worker polled SDP */
    memset(&bc, 0, sizeof(bc));
    psy.drv = &bc;
    bc.usb_psy = &psy;
    bc.service_up = true;
    bc.vbus_ready = true;
    bc.usb_real_type = POWER_SUPPLY_USB_TYPE_UNKNOWN;
    bc.usb_type = POWER_SUPPLY_USB_TYPE_UNKNOWN;
    bc.usb_icl = 100000;
    g_hw_real_type = POWER_SUPPLY_USB_TYPE_SDP;
    g_hw_adap_type = POWER_SUPPLY_USB_TYPE_SDP;
    g_set_calls = 0;
    g_get_calls = 0;
    call_dwc3_vbus_draw(&psy, 500);
    assert(g_get_calls == 4);
    assert(g_set_calls == 1 && g_last_set_icl == 500000 && bc.usb_icl == 500000);

    /* 3. Userspace sysfs peer-phone guard (100000 uA cap -> 3000000 uA release restores 500000 uA) */
    call_user_sysfs_icl(&psy, 100000);
    assert(g_set_calls == 2 && g_last_set_icl == 100000 && bc.user_icl_cap_ua == 100000);
    mu5250_bc_sync_sdp_icl(&bc, false);
    assert(bc.usb_icl == 100000);
    call_user_sysfs_icl(&psy, 3000000);
    assert(bc.user_icl_cap_ua == 0);
    assert(g_set_calls == 3 && g_last_set_icl == 500000 && bc.usb_icl == 500000);

    /* 4. Strict zero-write isolation on ALL non-SDP chargers & OTG Powerbank */
    const struct {{ u32 rt; u32 at; }} non_sdp[] = {{
        {{ POWER_SUPPLY_USB_TYPE_DCP, POWER_SUPPLY_USB_TYPE_DCP }},
        {{ QTI_POWER_SUPPLY_USB_TYPE_HVDCP, POWER_SUPPLY_USB_TYPE_DCP }},
        {{ QTI_POWER_SUPPLY_USB_TYPE_HVDCP_3, POWER_SUPPLY_USB_TYPE_DCP }},
        {{ QTI_POWER_SUPPLY_USB_TYPE_HVDCP_3P5, POWER_SUPPLY_USB_TYPE_DCP }},
        {{ QTI_POWER_SUPPLY_USB_TYPE_FLOAT, POWER_SUPPLY_USB_TYPE_DCP }},
        {{ POWER_SUPPLY_USB_TYPE_APPLE_BRICK_ID, POWER_SUPPLY_USB_TYPE_APPLE_BRICK_ID }},
        {{ POWER_SUPPLY_USB_TYPE_ACA, POWER_SUPPLY_USB_TYPE_ACA }},
        {{ POWER_SUPPLY_USB_TYPE_CDP, POWER_SUPPLY_USB_TYPE_CDP }},
        {{ POWER_SUPPLY_USB_TYPE_C, POWER_SUPPLY_USB_TYPE_C }},
        {{ POWER_SUPPLY_USB_TYPE_PD, POWER_SUPPLY_USB_TYPE_PD }},
        {{ POWER_SUPPLY_USB_TYPE_PD_DRP, POWER_SUPPLY_USB_TYPE_PD_DRP }},
        {{ POWER_SUPPLY_USB_TYPE_PD_PPS, POWER_SUPPLY_USB_TYPE_PD_PPS }},
        {{ POWER_SUPPLY_USB_TYPE_SDP, POWER_SUPPLY_USB_TYPE_C }},
        {{ POWER_SUPPLY_USB_TYPE_SDP, POWER_SUPPLY_USB_TYPE_PD }},
    }};
    for (size_t i = 0; i < sizeof(non_sdp) / sizeof(non_sdp[0]); i++) {{
        memset(&bc, 0, sizeof(bc));
        psy.drv = &bc;
        bc.usb_psy = &psy;
        bc.service_up = true;
        bc.vbus_ready = true;
        bc.usb_real_type = non_sdp[i].rt;
        bc.usb_type = non_sdp[i].at;
        bc.usb_icl = 2200000;
        g_set_calls = 0;
        call_dwc3_vbus_draw(&psy, 0);
        call_dwc3_vbus_draw(&psy, 2);
        call_dwc3_vbus_draw(&psy, 100);
        call_dwc3_vbus_draw(&psy, 500);
        call_dwc3_vbus_draw(&psy, 900);
        mu5250_bc_sync_sdp_icl(&bc, false);
        assert(g_set_calls == 0);
        assert(bc.usb_icl == 2200000);
    }}

    /* OTG Powerbank active on SDP -> strict zero writes */
    memset(&bc, 0, sizeof(bc));
    psy.drv = &bc;
    bc.usb_psy = &psy;
    bc.service_up = true;
    bc.vbus_ready = true;
    bc.usb_real_type = POWER_SUPPLY_USB_TYPE_SDP;
    bc.usb_type = POWER_SUPPLY_USB_TYPE_SDP;
    g_powerbank_on = true;
    g_set_calls = 0;
    call_dwc3_vbus_draw(&psy, 500);
    mu5250_bc_sync_sdp_icl(&bc, false);
    assert(g_set_calls == 0);

    printf("ALL SDP VBUS DRAW C STATE-MACHINE TESTS PASSED!\\n");
    return 0;
}}
"""
        with tempfile.TemporaryDirectory() as td:
            c_file = Path(td) / "test_sdp_icl.c"
            bin_file = Path(td) / "test_sdp_icl"
            c_file.write_text(c_harness)
            subprocess.run(
                ["cc", "-O2", "-Wall", "-Wextra", "-Werror", str(c_file), "-o", str(bin_file)],
                check=True,
            )
            out = subprocess.check_output([str(bin_file)], text=True)
            self.assertIn("ALL SDP VBUS DRAW C STATE-MACHINE TESTS PASSED!", out)


if __name__ == "__main__":
    unittest.main()
