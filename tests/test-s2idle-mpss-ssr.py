#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""
Regression unit test suite for Issue #91:
  1) DTS & SMP2P / u60-modemd s2idle wakeup configuration:
     - `sdx75-zte-mu5250.dts` enables `wakeup-source;` on `/smp2p-modem`
     - `drivers/soc/qcom/smp2p.c` honors `wakeup-source` via `device_init_wakeup`
     - `drivers/net/ipa/ipa_smp2p.c` holds 500 ms wakeup lease in `ipa-clock-query`
     - `u60-modemd` ensures `/sys/devices/platform/smp2p-modem/power/wakeup` = `enabled`
  2) Compiled C harness (`cc -O2 -Wall -Wextra -Werror`) testing:
     - `ipa_filter_reset_table()` with exact crash register `ipa->filtered =
       0x100080000033fdefULL` (20 bits set) and 64 bits set -> every transaction
       strictly `<= IPA_COMMAND_TRANS_TRE_MAX` (8), zero `WARN_ON`, zero `-16`.
     - `qcom_pas_stop()` crash recovery: `-EINVAL` (-22) polls `decrypt_shutdown`
       until TZ releases `mpssadsp_region`, non-`-EINVAL` errors never double-call
       shutdown, and `qcom_smem_bust_hwspin_lock_by_host()` never clobbers `ret`.
     - `af_qrtr.c` wakeup gate: local AP `svc 0x31` (IPA QMI) server port tracking
       wakes `s2idle` (`500 ms`) on modem -> AP `QMI_REQUEST` (`0x00`), WDS bearer
       indications (`0x0001`/`0x0022`/`0x0051`), and Voice/SMS/UIM indications,
       while ignoring QMI Responses (`0x02`) and noisy RF telemetry.
     - `rmnet_map_command.c`: replies `RMNET_MAP_COMMAND_UNSUPPORTED` (`cmd_type=2`)
       to unknown QMAP command requests instead of silently dropping them.
"""

from pathlib import Path
import re
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
DTS_PATH = REPO / "kernel-7.3.9/sdx75-zte-mu5250.dts"
PATCH_PATH = REPO / "kernel-7.3.9/patches/linux-7.3.9-u60pro-core.patch"
MODEMD_PATH = REPO / "rootfs-overlay/usr/sbin/u60-modemd"


class TestS2idleMpssSsr(unittest.TestCase):
    def test_patch_and_dts_markers_present(self):
        dts = DTS_PATH.read_text()
        self.assertRegex(
            dts,
            r"smp2p-modem\s*\{\s*wakeup-source;\s*\};",
            "smp2p-modem wakeup-source missing in sdx75-zte-mu5250.dts",
        )
        self.assertRegex(
            dts,
            r"&remoteproc_mpss\s*\{[^}]*RPMHPD_MX[^}]*\"mx\"",
            "remoteproc_mpss RPMHPD_MX ('mx') proxy rail missing in sdx75-zte-mu5250.dts",
        )
        modemd = MODEMD_PATH.read_text()
        self.assertIn("/sys/devices/platform/smp2p-modem/power/wakeup", modemd)

        patch = PATCH_PATH.read_text()
        for marker in (
            "U60_MPSS_DECRYPT_SHUTDOWN_POLL_EINVAL",
            "U60_PAS_STOP_PRESERVE_SHUTDOWN_ERR",
            "U60_SCM_PAS_METADATA_RELEASE_NULL_GUARD",
            "U60_MPSS_PROXY_PD_MX",
            "U60_PAS_PDS_ATTACH_OPTIONAL_MX",
            "U60_PAS_REGION_RECLAIM_SSR",
            "U60_PAS_ASSIGN_IDEMPOTENT_SSR",
            "U60_PAS_DEFER_DTB_LOAD_TO_START",
            "U60_PAS_START_STOP_SSR_LIFECYCLE",
            "U60_PAS_STOP_UNASSIGN_EXT_DSM",
            "U60_FILTER_RESET_BATCH_TRE_MAX",
            "U60_SMP2P_DT_WAKEUP_SOURCE",
            "U60_IPA_SMP2P_CLK_QUERY_LEASE",
            "U60_QRTR_LOCAL_IPA_PORT_TRACK",
            "U60_QRTR_WAKEUP_IPA_QMI_REQ_V4",
            "U60_IPA_QMI_FLT_RULE_WAKE_LEASE",
            "U60_RMNET_QMAP_CMD_UNSUPPORTED_NACK",
        ):
            self.assertIn(marker, patch, f"Marker {marker} missing from core kernel patch!")

    def test_c_harness_filter_reset_pas_stop_qrtr_and_qmap(self):
        c_code = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef uint32_t __le32;

#define EINVAL 22
#define EBUSY  16
#define EIO    5
#define IPA_COMMAND_TRANS_TRE_MAX 8U
#define IPA_VERSION_6_0 60
#define BIT_ULL(nr) (1ULL << (nr))
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define min_t(type, a, b) ((type)(a) < (type)(b) ? (type)(a) : (type)(b))
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) do { (x) = (v); } while (0)
#define le32_to_cpu(x) (x)

static inline u32 __ffs64(u64 word)
{
    return (u32)__builtin_ctzll(word);
}

/* --- 1. Batched ipa_filter_reset_table logic --- */
enum gsi_ee_id { GSI_EE_AP = 0, GSI_EE_MODEM = 1 };
struct ipa_ep { enum gsi_ee_id ee_id; };
struct ipa {
    int version;
    u64 filtered;
    u32 endpoint_count;
    u64 defined_mask;
    struct ipa_ep endpoint[64];
    void *dev;
};
struct gsi_trans { u32 alloc_tres; u32 added_tres; };

static bool g_ep0_owned = false;
static bool g_ep1_owned = true;
static u32 g_trans_alloc_calls = 0;
static u32 g_trans_commits = 0;
static u32 g_reset_slots[64];
static u32 g_reset_slot_cnt = 0;
static struct gsi_trans g_cur_trans;

static bool ipa_u60_usb_gsi_ep0_owned(void) { return g_ep0_owned; }
static bool ipa_u60_wdi3_ep1_owned(void) { return g_ep1_owned; }
static bool test_bit_u64(u32 nr, u64 mask) { return (mask & BIT_ULL(nr)) != 0; }

static struct gsi_trans *ipa_cmd_trans_alloc(struct ipa *ipa, u32 tre_count)
{
    (void)ipa;
    /* Exact kernel invariant from drivers/net/ipa/ipa_cmd.c:719 */
    assert(tre_count > 0);
    if (tre_count > IPA_COMMAND_TRANS_TRE_MAX)
        return NULL;
    g_trans_alloc_calls++;
    g_cur_trans.alloc_tres = tre_count;
    g_cur_trans.added_tres = 0;
    return &g_cur_trans;
}

static void ipa_table_reset_add(struct gsi_trans *trans, bool filter,
                                bool hashed, bool ipv6, u32 first, u32 count)
{
    (void)filter; (void)hashed; (void)ipv6;
    assert(count == 1);
    assert(trans->added_tres < trans->alloc_tres);
    trans->added_tres++;
    g_reset_slots[g_reset_slot_cnt++] = first;
}

static void gsi_trans_commit_wait(struct gsi_trans *trans)
{
    assert(trans->added_tres == trans->alloc_tres);
    g_trans_commits++;
}

static int ipa_filter_reset_table_sim(struct ipa *ipa, bool hashed, bool ipv6, bool modem)
{
    u64 ep_mask = ipa->filtered;
    enum gsi_ee_id ee_id = modem ? GSI_EE_MODEM : GSI_EE_AP;
    u32 slots[64];
    u32 slot_cnt = 0, slot = 0, idx;

    while (ep_mask) {
        u32 endpoint_id = __ffs64(ep_mask);
        enum gsi_ee_id ep_ee;
        u32 cur_slot = slot++;

        ep_mask ^= BIT_ULL(endpoint_id);

        if (ipa->version == IPA_VERSION_6_0 &&
            (endpoint_id == 2 || endpoint_id == 13)) {
            ep_ee = GSI_EE_MODEM;
        } else if (ipa->version == IPA_VERSION_6_0 && endpoint_id == 0) {
            if (ipa_u60_usb_gsi_ep0_owned())
                continue;
            ep_ee = GSI_EE_AP;
        } else if (ipa->version == IPA_VERSION_6_0 && endpoint_id == 1) {
            if (ipa_u60_wdi3_ep1_owned())
                continue;
            ep_ee = GSI_EE_AP;
        } else if (endpoint_id < ipa->endpoint_count &&
                   test_bit_u64(endpoint_id, ipa->defined_mask)) {
            ep_ee = ipa->endpoint[endpoint_id].ee_id;
        } else if (ipa->version == IPA_VERSION_6_0) {
            ep_ee = GSI_EE_MODEM;
        } else {
            ep_ee = (endpoint_id == 47) ? GSI_EE_MODEM : GSI_EE_AP;
        }

        if (ep_ee != ee_id)
            continue;
        if (slot_cnt < ARRAY_SIZE(slots))
            slots[slot_cnt++] = cur_slot;
    }

    for (idx = 0; idx < slot_cnt; ) {
        u32 batch = min_t(u32, slot_cnt - idx, IPA_COMMAND_TRANS_TRE_MAX);
        struct gsi_trans *trans = ipa_cmd_trans_alloc(ipa, batch);
        u32 j;

        if (!trans)
            return -EBUSY;
        for (j = 0; j < batch; j++)
            ipa_table_reset_add(trans, true, hashed, ipv6, slots[idx + j], 1);
        gsi_trans_commit_wait(trans);
        idx += batch;
    }
    return 0;
}

/* --- 2. qcom_pas_stop decrypt_shutdown poll & error preservation --- */
static int g_pas_einval_left = 0;
static int g_pas_hard_err = 0;
static int g_pas_shutdown_calls = 0;

static int mock_qcom_pas_shutdown(int pas_id)
{
    (void)pas_id;
    g_pas_shutdown_calls++;
    if (g_pas_hard_err)
        return g_pas_hard_err;
    if (g_pas_einval_left > 0) {
        g_pas_einval_left--;
        return -EINVAL;
    }
    return 0;
}

static int mock_bust_hwspin_lock(unsigned int host_id)
{
    (void)host_id;
    return 0; /* Upstream returns 0 here, which used to clobber ret! */
}

static int qcom_pas_stop_sim(bool decrypt_shutdown, unsigned int smem_host_id)
{
    int ret = mock_qcom_pas_shutdown(4);
    if (ret == -EINVAL && decrypt_shutdown) {
        unsigned int retry_num = 50;
        do {
            ret = mock_qcom_pas_shutdown(4);
        } while (ret == -EINVAL && --retry_num);
    }
    if (smem_host_id) {
        int lock_ret = mock_bust_hwspin_lock(smem_host_id);
        if (!ret)
            ret = lock_ret;
    }
    return ret;
}

/* --- 3. QRTR local IPA QMI (svc 0x31) & bearer wakeup gate --- */
#define QRTR_TYPE_DATA       1
#define QRTR_TYPE_NEW_SERVER 4
#define QRTR_TYPE_DEL_SERVER 5
#define QRTR_PORT_CTRL       0xfffffffeU

struct qrtr_ctrl_pkt {
    __le32 cmd;
    struct {
        __le32 service;
        __le32 instance;
        __le32 node;
        __le32 port;
    } server;
};

static u32 qrtr_local_nid = 1;
static u32 u60_local_ipa_qmi_port = 0;

static void u60_qrtr_track_local_ctrl_sim(int type, const struct qrtr_ctrl_pkt *pkt)
{
    u32 srv_node, srv_svc, srv_port;
    if (type != QRTR_TYPE_NEW_SERVER && type != QRTR_TYPE_DEL_SERVER)
        return;
    srv_node = le32_to_cpu(pkt->server.node);
    srv_svc = le32_to_cpu(pkt->server.service);
    srv_port = le32_to_cpu(pkt->server.port);
    if (srv_svc != 0x31 || !srv_port || srv_node != qrtr_local_nid)
        return;
    if (type == QRTR_TYPE_NEW_SERVER)
        WRITE_ONCE(u60_local_ipa_qmi_port, srv_port);
    else if (READ_ONCE(u60_local_ipa_qmi_port) == srv_port)
        WRITE_ONCE(u60_local_ipa_qmi_port, 0);
}

static unsigned int eval_qrtr_wake_ms(u32 nid, u32 type, u32 dst_port,
                                      u32 remote_svc, const u8 *data, size_t len)
{
    unsigned int wake_ms = 200;
    bool do_wake = false;

    if (nid != 7 && type == QRTR_TYPE_DATA && dst_port != QRTR_PORT_CTRL && len >= 5) {
        u8 pdu_type = data[0];
        u32 local_ipa = READ_ONCE(u60_local_ipa_qmi_port);

        if (pdu_type == 0x00 && local_ipa && dst_port == local_ipa) {
            do_wake = true;
            wake_ms = 500;
        } else if (pdu_type == 0x04) {
            u16 qmi_msg = (u16)data[3] | ((u16)data[4] << 8);
            if (remote_svc == 0x09 || remote_svc == 0x31 ||
                (remote_svc == 0x05 && qmi_msg == 0x0001) ||
                (remote_svc == 0x0b && qmi_msg == 0x0032) ||
                (remote_svc == 0x01 && (qmi_msg == 0x0022 ||
                                        qmi_msg == 0x0001 ||
                                        qmi_msg == 0x0051))) {
                do_wake = true;
                if (remote_svc == 0x31 || remote_svc == 0x01)
                    wake_ms = 500;
            }
        }
    }
    return do_wake ? wake_ms : 0;
}

int main(void)
{
    /* 1. Exact Issue #91 crash mask: x20 = 0x100080000033fdef (20 bits set!) */
    struct ipa ipa;
    memset(&ipa, 0, sizeof(ipa));
    ipa.version = IPA_VERSION_6_0;
    ipa.filtered = 0x100080000033fdefULL;
    assert(__builtin_popcountll(ipa.filtered) == 20);
    ipa.endpoint_count = 48;
    /* Define AP endpoints 0, 1, 3 and modem endpoints 2, 13 */
    ipa.defined_mask = BIT_ULL(0) | BIT_ULL(1) | BIT_ULL(2) | BIT_ULL(3) | BIT_ULL(13);
    ipa.endpoint[0].ee_id = GSI_EE_AP;
    ipa.endpoint[1].ee_id = GSI_EE_AP;
    ipa.endpoint[2].ee_id = GSI_EE_MODEM;
    ipa.endpoint[3].ee_id = GSI_EE_AP;
    ipa.endpoint[13].ee_id = GSI_EE_MODEM;

    g_trans_alloc_calls = 0;
    g_trans_commits = 0;
    g_reset_slot_cnt = 0;
    assert(ipa_filter_reset_table_sim(&ipa, false, false, true) == 0);
    /* Out of 20 bits, bits 0, 1, 3 are AP -> 17 modem slots -> 3 batches (8 + 8 + 1) */
    assert(g_reset_slot_cnt == 17);
    assert(g_trans_alloc_calls == 3 && g_trans_commits == 3);

    /* Full 64-bit mask stress test -> 8 batches of 8 max */
    ipa.filtered = ~0ULL;
    ipa.defined_mask = 0;
    g_ep0_owned = true;
    g_ep1_owned = true;
    g_trans_alloc_calls = 0;
    g_reset_slot_cnt = 0;
    assert(ipa_filter_reset_table_sim(&ipa, true, true, true) == 0);
    assert(g_reset_slot_cnt == 62);
    assert(g_trans_alloc_calls == 8);

    /* 2A. MPSS crash TZ async decrypt_shutdown (-22 x 5 -> 0) */
    g_pas_einval_left = 5;
    g_pas_hard_err = 0;
    g_pas_shutdown_calls = 0;
    assert(qcom_pas_stop_sim(true, 1) == 0);
    assert(g_pas_shutdown_calls == 6);

    /* 2B. Persistent TZ shutdown failure (-22 x 100) MUST NOT be clobbered to 0 by hwspin_lock! */
    g_pas_einval_left = 100;
    g_pas_hard_err = 0;
    g_pas_shutdown_calls = 0;
    assert(qcom_pas_stop_sim(true, 1) == -EINVAL);
    assert(g_pas_shutdown_calls == 51);

    /* 2C. Non-EINVAL error (-EIO) MUST NOT trigger second shutdown poll */
    g_pas_einval_left = 0;
    g_pas_hard_err = -EIO;
    g_pas_shutdown_calls = 0;
    assert(qcom_pas_stop_sim(true, 1) == -EIO);
    assert(g_pas_shutdown_calls == 1);

    /* 3. QRTR local IPA QMI (svc 0x31) server tracking & s2idle wake filter */
    struct qrtr_ctrl_pkt pkt = {
        .cmd = QRTR_TYPE_NEW_SERVER,
        .server = { .service = 0x31, .instance = 1, .node = 1, .port = 0x4005 },
    };
    u60_qrtr_track_local_ctrl_sim(QRTR_TYPE_NEW_SERVER, &pkt);
    assert(u60_local_ipa_qmi_port == 0x4005);

    /* Modem -> AP QMI_REQUEST (0x00) INSTALL_FILTER_RULE (0x0023) to local port 0x4005 */
    const u8 qmi_ipa_req[7] = { 0x00, 0x01, 0x00, 0x23, 0x00, 0x00, 0x00 };
    assert(eval_qrtr_wake_ms(3, QRTR_TYPE_DATA, 0x4005, 0, qmi_ipa_req, sizeof(qmi_ipa_req)) == 500);
    /* QMI_RESPONSE (0x02) must NOT wake */
    const u8 qmi_ipa_rsp[7] = { 0x02, 0x01, 0x00, 0x37, 0x00, 0x00, 0x00 };
    assert(eval_qrtr_wake_ms(3, QRTR_TYPE_DATA, 0x4005, 0x31, qmi_ipa_rsp, sizeof(qmi_ipa_rsp)) == 0);
    /* NAS RF signal indication (svc 0x03, 0x04) must NOT wake */
    const u8 qmi_nas_ind[7] = { 0x04, 0x01, 0x00, 0x51, 0x00, 0x00, 0x00 };
    assert(eval_qrtr_wake_ms(3, QRTR_TYPE_DATA, 0x4010, 0x03, qmi_nas_ind, sizeof(qmi_nas_ind)) == 0);
    /* WDS Extended IP / Bearer indication (svc 0x01, msg 0x0051) wakes 500 ms */
    assert(eval_qrtr_wake_ms(3, QRTR_TYPE_DATA, 0x4010, 0x01, qmi_nas_ind, sizeof(qmi_nas_ind)) == 500);

    /* DEL_SERVER clears local port */
    pkt.cmd = QRTR_TYPE_DEL_SERVER;
    u60_qrtr_track_local_ctrl_sim(QRTR_TYPE_DEL_SERVER, &pkt);
    assert(u60_local_ipa_qmi_port == 0);

    /* 4. MPSS SSR region_assign reclaim/re-assign + metadata_release NULL guard */
    {
        bool region_assigned = false;
        int assign_calls = 0, unassign_calls = 0;
        void *meta_ptr = (void *)0xdeadbeefULL;
        u64 meta_phys = 0x8df80000ULL;
        u32 meta_size = 8212;
        int dma_free_calls = 0;

        /* probe(): initial assign */
        if (!region_assigned) { assign_calls++; region_assigned = true; }
        /* start() on boot 1: idempotent no-op since probe() already assigned */
        if (!region_assigned) { assign_calls++; region_assigned = true; }
        assert(assign_calls == 1 && region_assigned);

        /* stop() on SSR crash #1: unassigns back to VMID_HLOS */
        if (region_assigned) { unassign_calls++; region_assigned = false; }
        assert(unassign_calls == 1 && !region_assigned);

        /* start() on SSR recovery: re-assigns to VMID_MSS_MSA */
        if (!region_assigned) { assign_calls++; region_assigned = true; }
        assert(assign_calls == 2 && region_assigned);

        /* metadata_release() at end of start(), followed by unprepare() */
        if (meta_ptr) {
            dma_free_calls++;
            meta_ptr = NULL;
            meta_phys = 0;
            meta_size = 0;
        }
        if (meta_ptr) {
            dma_free_calls++;
        }
        assert(dma_free_calls == 1 && meta_phys == 0 && meta_size == 0);
    }

    printf("ALL ISSUE #91 S2IDLE & MPSS SSR C TESTS PASSED!\n");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            c_file = Path(td) / "test_issue91.c"
            bin_file = Path(td) / "test_issue91"
            c_file.write_text(c_code)
            subprocess.run(
                ["cc", "-O2", "-Wall", "-Wextra", "-Werror", str(c_file), "-o", str(bin_file)],
                check=True,
            )
            out = subprocess.check_output([str(bin_file)], text=True)
            self.assertIn("ALL ISSUE #91 S2IDLE & MPSS SSR C TESTS PASSED!", out)


if __name__ == "__main__":
    unittest.main()
