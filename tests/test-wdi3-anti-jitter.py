#!/usr/bin/env python3
"""
Regression test verifying:
  1. WDI3 hardware flowtable anti-thrashing, P2P UDP fan-out / per-client slot
     caps, 4-tier victim hierarchy protecting non-fanout non-QUIC game/voice UDP
     flows (>= 30s idle), and single-flow DL FnR counter refresh.
  2. QMI 0x37 DL filter sync coalescing, rule-set deduplication, bounded
     -EAGAIN retry backoff, and `ipa_qmi.c` QRTR node isolation (`ipa_server_bye`
     & `ipa_client_del_server` ignoring Wi-Fi QRTR node 7 BYE broadcasts).
  3. MLO TX-stall DTIM3 debounce + strict dormant 2.4 GHz RX activity gate
     (`ath12k_mac_u60_has_unreclaimed_2g_rx`), eliminating false-positive
     `WMI_PEER_AUTHORIZE` TQM queue resets during pure 5 GHz gaming.
  4. Full-hydration RX refill wakeup gating.
"""

import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
WDI3_C = (ROOT / "kernel-7.3.9" / "ipa_wdi3_u60.c").read_text(encoding="utf-8")
ATH_WDI3_C = (ROOT / "kernel-7.3.9" / "ath12k_wdi3_u60.c").read_text(encoding="utf-8")
PATCH_PATH = ROOT / "kernel-7.3.9" / "patches" / "linux-7.3.9-u60pro-core.patch"


class Wdi3AntiJitterTest(unittest.TestCase):
    def test_udp_fanout_and_game_udp_protection_tiers(self):
        self.assertIn("#define U60_WDI3_MAX_UDP_FANOUT_PER_SPORT\t2U", WDI3_C)
        self.assertIn("#define U60_WDI3_MAX_UDP_HW_PER_CLIENT\t\t10U", WDI3_C)
        self.assertIn("#define U60_WDI3_MIN_HW_HOLD_JIFFIES\t\t(2 * HZ)", WDI3_C)
        self.assertIn("#define U60_WDI3_QUIC_UDP_IDLE_JIFFIES\t\t(5 * HZ)", WDI3_C)
        self.assertIn("#define U60_WDI3_TCP_IDLE_EVICT_JIFFIES\t\t(8 * HZ)", WDI3_C)
        self.assertIn("#define U60_WDI3_GAME_UDP_IDLE_JIFFIES\t\t(30 * HZ)", WDI3_C)
        self.assertIn("u60_wdi3_is_quic_udp_flow(", WDI3_C)
        self.assertIn("u60_wdi3_count_peer_rt_hw_locked(", WDI3_C)
        self.assertIn("u60_wdi3_count_udp_sport_locked(", WDI3_C)
        self.assertIn("u60_wdi3_count_client_udp_hw_locked(", WDI3_C)
        self.assertIn("g_wdi3.fanout_skipped++;", WDI3_C)
        self.assertIn("g_wdi3.client_cap_skipped++;", WDI3_C)
        self.assertIn("g_wdi3.game_udp_protected++;", WDI3_C)
        self.assertIn("bi_anti_thrash: fanout_skip=%llu", WDI3_C)

    def test_qmi_0x37_coalescing_dedup_and_eagain_backoff(self):
        self.assertIn("struct delayed_work qmi_dl_work;", WDI3_C)
        self.assertIn("#define U60_WDI3_QMI_DL_BATCH_MS\t\t50U", WDI3_C)
        self.assertIn("#define U60_WDI3_QMI_DL_MIN_INTERVAL_MS\t\t400U", WDI3_C)
        self.assertIn("#define U60_WDI3_QMI_DL_EAGAIN_MAX_RETRIES\t16U", WDI3_C)
        self.assertIn("u60_wdi3_sched_qmi_dl(bool immediate)", WDI3_C)
        self.assertIn("u60_wdi3_flush_qmi_dl_sync(void)", WDI3_C)
        self.assertIn("memcmp(rules, g_wdi3.last_qmi_dl_rules,", WDI3_C)
        self.assertIn("g_wdi3.qmi_dl_dedup_skips++;", WDI3_C)
        self.assertIn("g_wdi3.qmi_dl_eagain_retries++;", WDI3_C)
        self.assertIn("qmi_dl_anti_jitter: coalesced=%llu dedup=%llu", WDI3_C)
        self.assertNotIn("schedule_work(&g_wdi3.qmi_dl_work)", WDI3_C)
        self.assertNotIn("flush_work(&g_wdi3.qmi_dl_work)", WDI3_C)
        self.assertNotIn("cancel_work_sync(&g_wdi3.qmi_dl_work)", WDI3_C)

    def test_wdi3_rx_full_hydration_wakeup_gate(self):
        self.assertIn("ath12k_u60_wdi3_rx_needs_hydration(struct ath12k_dp *dp)", ATH_WDI3_C)
        self.assertIn("atomic_read(&dp->u60_rx_refill_deficit) > 0", ATH_WDI3_C)
        self.assertIn("atomic_read(&dp->u60_rx_hydrated) < max_hyd", ATH_WDI3_C)
        watch_pos = ATH_WDI3_C.index("bool ath12k_u60_wdi3_should_watch_rx_rings")
        watch_slice = ATH_WDI3_C[watch_pos : watch_pos + 500]
        self.assertIn("ath12k_u60_wdi3_rx_needs_hydration(dp)", watch_slice)
        pkt_pos = ATH_WDI3_C.index("static void ath12k_u60_wdi3_on_rx_peer_pkt")
        pkt_slice = ATH_WDI3_C[pkt_pos : pkt_pos + 800]
        self.assertIn("ath12k_u60_wdi3_rx_needs_hydration(dp)", pkt_slice)

    def test_qmi_bye_isolation_and_mlo_2g_rx_gate_in_core_patch(self):
        self.assertTrue(PATCH_PATH.exists(), "core kernel patch missing")
        patch_txt = PATCH_PATH.read_text(encoding="utf-8")
        for marker in (
            "U60_ATH12K_MLO_TX_STALL_DTIM3_DEBOUNCE",
            "380ULL * NSEC_PER_MSEC",
            "1000ULL * NSEC_PER_MSEC",
            "U60_ATH12K_WIFI7_NOTE_STA_TX_ENQ_HW80211_ONLY",
            "U60_IPA_QMI_BYE_MODEM_NODE_FILTER",
            "U60_IPA_QMI_CLIENT_DEL_SERVER_MODEM_NODE",
            "U60_ATH12K_STA_LAST_2G_RX_NS",
            "U60_ATH12K_MLO_TX_STALL_REQUIRE_2G_RX",
            "U60_ATH12K_TX_WD_GATE_ON_2G_RX",
            "U60_ATH12K_TX_ENQ_GATE_ON_2G_RX",
            "U60_ATH12K_WDI3_RX_TX_STALL_GATE_ON_2G_RX",
        ):
            self.assertIn(marker, patch_txt, f"Missing marker {marker} in core patch")

    def test_c_behavioral_harness_qmi_bye_mlo_gate_and_victim_tiers(self):
        c_src = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;

#define AF_QIPCRTR 42
#define EAGAIN 11
#define IPPROTO_TCP 6
#define IPPROTO_UDP 17
#define HZ 250ULL
#define NSEC_PER_MSEC 1000000ULL
#define NSEC_PER_SEC  1000000000ULL

/* --- 1. IPA QMI server_bye & client_del_server node isolation --- */
struct sockaddr_qrtr {
    u16 sq_family;
    u16 sq_port;
    u32 sq_node;
};

struct ipa_qmi_sim {
    struct sockaddr_qrtr modem_sq;
    bool modem_ready;
    bool indication_requested;
    bool indication_sent;
};

static void sim_ipa_client_new_server(struct ipa_qmi_sim *q, u32 node, u16 port)
{
    q->modem_sq.sq_family = AF_QIPCRTR;
    q->modem_sq.sq_node = node;
    q->modem_sq.sq_port = port;
    q->modem_ready = true;
}

static void sim_ipa_server_bye(struct ipa_qmi_sim *q, unsigned int node)
{
    if (!q->modem_sq.sq_family || q->modem_sq.sq_node != node)
        return;
    memset(&q->modem_sq, 0, sizeof(q->modem_sq));
    q->modem_ready = false;
    q->indication_requested = false;
    q->indication_sent = false;
}

static int sim_qmi_0x37_install(const struct ipa_qmi_sim *q)
{
    if (!q->modem_ready || !q->modem_sq.sq_family)
        return -EAGAIN;
    return 0;
}

/* --- 2. ath12k MLO TX-stall 2.4 GHz RX evidence gate --- */
struct mlo_sta_sim {
    u64 last_rx_act_ns;
    u64 last_2g_rx_ns;
    u64 last_reclaim_ns;
    u64 tx_compl_seq;
    u64 stall_base_compl;
    u64 stall_since_ns;
    u64 reclaim_exec_cnt;
    u64 reclaim_dp_cnt;
    u64 reclaim_tx_stall_cnt;
};

static bool sim_has_unreclaimed_2g_rx(const struct mlo_sta_sim *s)
{
    return s->last_2g_rx_ns != 0 && s->last_2g_rx_ns > s->last_reclaim_ns;
}

static void sim_on_2g_dp_rx(struct mlo_sta_sim *s, u64 now_ns)
{
    s->last_2g_rx_ns = now_ns;
    if (!s->last_reclaim_ns || now_ns - s->last_reclaim_ns >= 2ULL * NSEC_PER_MSEC) {
        s->last_reclaim_ns = now_ns;
        s->reclaim_dp_cnt++;
        s->reclaim_exec_cnt++;
    }
}

static void sim_note_tx_enq(struct mlo_sta_sim *s, u64 now_ns)
{
    if (!sim_has_unreclaimed_2g_rx(s)) {
        s->stall_since_ns = 0;
        return;
    }
    if (!s->last_rx_act_ns || now_ns - s->last_rx_act_ns > 3ULL * NSEC_PER_SEC) {
        s->stall_since_ns = 0;
        return;
    }
    if (!s->stall_since_ns || s->tx_compl_seq != s->stall_base_compl) {
        s->stall_base_compl = s->tx_compl_seq;
        s->stall_since_ns = now_ns;
    } else if (now_ns - s->stall_since_ns >= 380ULL * NSEC_PER_MSEC) {
        s->stall_since_ns = now_ns;
        if (!s->last_reclaim_ns || now_ns - s->last_reclaim_ns >= 1000ULL * NSEC_PER_MSEC) {
            s->last_reclaim_ns = now_ns;
            s->reclaim_tx_stall_cnt++;
            s->reclaim_exec_cnt++;
        }
    }
}

/* --- 3. WDI3 4-tier victim selection & game UDP protection --- */
struct bi_flow_sim {
    bool used;
    u8 proto;
    u16 sport_h;
    u16 dport_h;
    u32 client_ip;
    u8 ap_rt_idx;
    u64 hw_installed_j;
    u64 last_used_j;
    u64 last_ul_pkts;
    u64 hw_ul_pkts;
    u64 last_dl_pkts;
    u64 hw_dl_pkts;
};

static bool sim_is_quic(const struct bi_flow_sim *c)
{
    return c->proto == IPPROTO_UDP &&
           (c->dport_h == 443 || c->dport_h == 8443 ||
            c->sport_h == 443 || c->sport_h == 8443);
}

static int sim_find_victim(struct bi_flow_sim *flows, int n, u64 now,
                           u8 new_proto, u64 *out_game_prot)
{
    int victim = -1, victim_tier = 0;
    u64 victim_age = 0;

    for (int k = 0; k < n; k++) {
        struct bi_flow_sim *c = &flows[k];
        int tier = 0;
        if (!c->used)
            continue;
        if (now - c->hw_installed_j < 2 * HZ)
            continue;
        if (c->hw_ul_pkts > c->last_ul_pkts) {
            c->last_ul_pkts = c->hw_ul_pkts;
            c->last_used_j = now;
            continue;
        }
        int peer_cnt = 0;
        for (int j = 0; j < n; j++)
            if (flows[j].used && flows[j].ap_rt_idx == c->ap_rt_idx)
                peer_cnt++;
        if (peer_cnt == 1 && c->hw_dl_pkts > c->last_dl_pkts) {
            c->last_dl_pkts = c->hw_dl_pkts;
            c->last_used_j = now;
            continue;
        }
        u64 age = now > c->last_used_j ? now - c->last_used_j : 0;
        if (c->proto == IPPROTO_UDP) {
            int sport_cnt = 0;
            for (int j = 0; j < n; j++)
                if (flows[j].used && flows[j].proto == IPPROTO_UDP &&
                    flows[j].client_ip == c->client_ip &&
                    flows[j].sport_h == c->sport_h)
                    sport_cnt++;
            bool is_fanout = sport_cnt > 1;
            bool is_quic = sim_is_quic(c);
            if (is_fanout && age >= 2 * HZ)
                tier = 4;
            else if (is_quic && (age >= 5 * HZ ||
                     (new_proto == IPPROTO_TCP && c->last_ul_pkts == 0)))
                tier = 3;
            else if (!is_fanout && !is_quic) {
                if (age >= 30 * HZ || (c->last_ul_pkts == 0 && age >= 10 * HZ))
                    tier = 1;
                else if (age >= 3 * HZ)
                    (*out_game_prot)++;
            }
        } else if (age >= 8 * HZ) {
            tier = 2;
        }
        if (tier > 0 && (victim < 0 || tier > victim_tier ||
                         (tier == victim_tier && age >= victim_age))) {
            victim = k;
            victim_tier = tier;
            victim_age = age;
        }
    }
    return victim;
}

int main(void)
{
    /* 1. Verify QRTR BYE node filter */
    struct ipa_qmi_sim qmi = {0};
    sim_ipa_client_new_server(&qmi, 3, 0x4005); /* MPSS node 3 */
    qmi.indication_requested = true;
    qmi.indication_sent = true;
    assert(sim_qmi_0x37_install(&qmi) == 0);

    /* Wi-Fi WCN7850 node 7 SSR BYE must NOT touch modem node 3! */
    sim_ipa_server_bye(&qmi, 7);
    assert(qmi.modem_ready == true);
    assert(qmi.modem_sq.sq_node == 3);
    assert(sim_qmi_0x37_install(&qmi) == 0);

    /* Genuine MPSS node 3 SSR BYE MUST tear down modem state */
    sim_ipa_server_bye(&qmi, 3);
    assert(qmi.modem_ready == false);
    assert(qmi.modem_sq.sq_family == 0);
    assert(sim_qmi_0x37_install(&qmi) == -EAGAIN);

    /* 2. Verify MLO TX-stall 2.4 GHz RX gate */
    struct mlo_sta_sim sta = {0};
    u64 t = 10ULL * NSEC_PER_SEC;
    sta.last_rx_act_ns = t;
    /* Pure 5 GHz gaming with PSM / dropped software frame: 0 reclaims! */
    sim_note_tx_enq(&sta, t);
    sim_note_tx_enq(&sta, t + 450ULL * NSEC_PER_MSEC);
    assert(sta.reclaim_exec_cnt == 0);
    assert(sta.reclaim_tx_stall_cnt == 0);

    /* Normal 2.4 GHz frame reclaimed immediately in <2ms -> still 0 tx_stall! */
    t += 2ULL * NSEC_PER_SEC;
    sta.last_rx_act_ns = t;
    sim_on_2g_dp_rx(&sta, t);
    assert(sta.reclaim_dp_cnt == 1);
    assert(sta.reclaim_exec_cnt == 1);
    sim_note_tx_enq(&sta, t + 10ULL * NSEC_PER_MSEC);
    sim_note_tx_enq(&sta, t + 500ULL * NSEC_PER_MSEC);
    assert(sta.reclaim_tx_stall_cnt == 0);
    assert(sta.reclaim_exec_cnt == 1);

    /* Debounced 2.4 GHz frame 0.5ms after reclaim + 400ms TX stall -> 1 fallback reclaim */
    sim_on_2g_dp_rx(&sta, t + 500000ULL); /* 0.5ms < 2ms debounce */
    assert(sta.reclaim_dp_cnt == 1);
    sta.last_rx_act_ns = t + 650ULL * NSEC_PER_MSEC;
    sim_note_tx_enq(&sta, t + 700ULL * NSEC_PER_MSEC);
    sta.last_rx_act_ns = t + 1100ULL * NSEC_PER_MSEC;
    sim_note_tx_enq(&sta, t + 1150ULL * NSEC_PER_MSEC);
    assert(sta.reclaim_tx_stall_cnt == 1);
    assert(sta.reclaim_exec_cnt == 2);
    /* Disarmed once u60_last_reclaim_ns >= u60_last_2g_rx_ns */
    sta.last_rx_act_ns = t + 2500ULL * NSEC_PER_MSEC;
    sim_note_tx_enq(&sta, t + 2200ULL * NSEC_PER_MSEC);
    sim_note_tx_enq(&sta, t + 2650ULL * NSEC_PER_MSEC);
    assert(sta.reclaim_tx_stall_cnt == 1);

    /* 3. Verify 4-tier victim hierarchy & game UDP protection */
    u64 now = 100 * HZ, game_prot = 0;
    struct bi_flow_sim flows[6] = {
        /* 0: Game UDP :80 (idle 12s during respawn) - MUST NOT be evicted! */
        { .used = true, .proto = IPPROTO_UDP, .sport_h = 57417, .dport_h = 80,
          .client_ip = 0xc0a800caU, .ap_rt_idx = 18, .hw_installed_j = 10 * HZ,
          .last_used_j = now - 12 * HZ, .last_ul_pkts = 50, .hw_ul_pkts = 50 },
        /* 1: Game UDP :5010 (idle 7s) - MUST NOT be evicted! */
        { .used = true, .proto = IPPROTO_UDP, .sport_h = 52976, .dport_h = 5010,
          .client_ip = 0xc0a800caU, .ap_rt_idx = 18, .hw_installed_j = 10 * HZ,
          .last_used_j = now - 7 * HZ, .last_ul_pkts = 20, .hw_ul_pkts = 20 },
        /* 2: Idle TCP :443 (idle 9s -> tier 2) */
        { .used = true, .proto = IPPROTO_TCP, .sport_h = 51000, .dport_h = 443,
          .client_ip = 0xc0a8007bU, .ap_rt_idx = 17, .hw_installed_j = 50 * HZ,
          .last_used_j = now - 9 * HZ, .last_ul_pkts = 15, .hw_ul_pkts = 15 },
        /* 3: Idle QUIC UDP :443 (idle 6s -> tier 3) */
        { .used = true, .proto = IPPROTO_UDP, .sport_h = 54000, .dport_h = 443,
          .client_ip = 0xc0a8007bU, .ap_rt_idx = 17, .hw_installed_j = 60 * HZ,
          .last_used_j = now - 6 * HZ, .last_ul_pkts = 8, .hw_ul_pkts = 8 },
        /* 4 & 5: Fanout UDP sharing sport 61000 (idle 3s -> tier 4) */
        { .used = true, .proto = IPPROTO_UDP, .sport_h = 61000, .dport_h = 3478,
          .client_ip = 0xc0a8007bU, .ap_rt_idx = 17, .hw_installed_j = 70 * HZ,
          .last_used_j = now - 3 * HZ, .last_ul_pkts = 2, .hw_ul_pkts = 2 },
        { .used = true, .proto = IPPROTO_UDP, .sport_h = 61000, .dport_h = 3479,
          .client_ip = 0xc0a8007bU, .ap_rt_idx = 17, .hw_installed_j = 70 * HZ,
          .last_used_j = now - 4 * HZ, .last_ul_pkts = 2, .hw_ul_pkts = 2 },
    };

    /* Tier 4 (older fanout slot 5) evicted first */
    int v1 = sim_find_victim(flows, 6, now, IPPROTO_TCP, &game_prot);
    assert(v1 == 5);
    assert(game_prot >= 2);
    flows[5].used = false; /* slot 4 is no longer fanout! */

    /* Tier 3 (QUIC :443 slot 3) evicted next */
    int v2 = sim_find_victim(flows, 6, now, IPPROTO_TCP, &game_prot);
    assert(v2 == 3);
    flows[3].used = false;

    /* Tier 2 (idle TCP :443 slot 2) evicted next */
    int v3 = sim_find_victim(flows, 6, now, IPPROTO_TCP, &game_prot);
    assert(v3 == 2);
    flows[2].used = false;
    flows[4].used = false;

    /* Only game UDP slots 0 & 1 remain (idle 12s & 7s < 30s) -> NO victim (-1)! */
    int v4 = sim_find_victim(flows, 6, now, IPPROTO_TCP, &game_prot);
    assert(v4 == -1);

    /* Single-flow DL FnR counter refresh keeps DL-heavy stream alive */
    flows[1].used = false; /* Now slot 0 is the sole HW flow on ap_rt_idx=18 */
    flows[0].last_used_j = now - 35 * HZ;
    flows[0].hw_dl_pkts = flows[0].last_dl_pkts + 100;
    int v5 = sim_find_victim(flows, 6, now, IPPROTO_TCP, &game_prot);
    assert(v5 == -1);
    assert(flows[0].last_used_j == now);

    printf("ALL_C_HARNESS_ASSERTIONS_PASSED\n");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            c_file = pathlib.Path(td) / "harness.c"
            bin_file = pathlib.Path(td) / "harness"
            c_file.write_text(c_src, encoding="utf-8")
            subprocess.run(
                ["cc", "-O2", "-Wall", "-Wextra", "-Werror", str(c_file), "-o", str(bin_file)],
                check=True,
            )
            out = subprocess.check_output([str(bin_file)], text=True)
            self.assertIn("ALL_C_HARNESS_ASSERTIONS_PASSED", out)


if __name__ == "__main__":
    unittest.main()
