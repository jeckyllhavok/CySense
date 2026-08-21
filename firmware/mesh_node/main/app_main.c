/*
 * Bistatic mesh node — ONE firmware image for every node in the mesh. Each node
 * determines its own role (TX or RX) at boot, so you flash the identical binary
 * everywhere. The role is taken from NVS ("csi_cfg" key "role") if set, and
 * otherwise falls back to matching the node's own MAC against TX_SUFFIX below.
 *
 *   TX role: broadcasts an ESP-NOW beacon at SEND_FREQ_HZ, max TX power, does
 *            NOT compute or upload CSI (keeps its radio time free for sending).
 *   RX role: does not transmit; computes CSI on every received TX beacon
 *            (gain-compensated) and forwards it to the server over UDP.
 *
 * Rationale (see docs/JOURNEY.md): a full mesh where every node both sends and
 * receives works for coarse presence, but for higher sample rates and cleaner
 * per-link SNR (needed for breathing detection), a small number of dedicated
 * TX beacons + many RX listeners ("bistatic" links, one per TX-RX pair) beats
 * N-to-N broadcasting — see WiFi-Ghost (github.com/heyfinal/wifi-ghost) for the
 * same idea applied to a single TX/multi-RX topology.
 *
 * Config-over-air (OTA):
 *   - Role (TX/RX) and beacon rate live in NVS "csi_cfg" (keys "role"/"tx_hz")
 *     with a FALLBACK to the MAC-suffix logic, so with no NVS keys set a node
 *     behaves exactly as before.
 *   - A command listener on UDP :5008 (PING / ROLE / HZ / OTA / REBOOT) lets you
 *     re-assign roles, retune the beacon rate, and push new firmware wirelessly —
 *     no re-flash, no walking to the node. This is what makes an automated
 *     "which set of nodes should be TX?" geometry sweep possible from the server.
 *   - Rollback: an image installed over the air only marks itself valid after it
 *     re-associates to WiFi; otherwise it auto-reverts on the next reset, so a
 *     bad OTA can never brick a node mounted out of reach.
 *
 * WiFi creds are read from NVS namespace "csi_cfg" if you provision devices
 * that way; otherwise they fall back to wifi_creds.h (gitignored — copy
 * wifi_creds.h.example and fill in your own SSID/password before building).
 * All nodes pin to one fixed WiFi channel so STA (for the UDP uplink) and
 * ESP-NOW (for the mesh beacons) can coexist without a channel switch.
 *
 * UDP packet to the server (little-endian):
 *   magic[4]="MESH" | node_id(1) | my_mac[6] | peer_mac[6] | rssi(i8) |
 *   channel(1) | gain_x256(u16) | csi_len(u16) | csi_data[csi_len] (raw int8)
 * key per link = (my_mac, peer_mac); the server normalizes each link against
 * its own empty-room baseline (see server/config/ + docs/CALIBRATION.md).
 */
#include <string.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "nvs_flash.h"
#include "nvs.h"
#include "esp_mac.h"
#include "esp_log.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_now.h"
#include "esp_ota_ops.h"
#include "esp_https_ota.h"
#include "esp_http_client.h"
#include "esp_csi_gain_ctrl.h"
#include "wifi_creds.h"

#define MESH_CHANNEL     11   /* Fixed WiFi channel all nodes associate on. Pick the
                                 channel your home router actually uses (check both
                                 bands/APs if you have a mesh router) and disable
                                 router auto-channel — a channel mismatch between
                                 nodes silently splits your mesh into deaf islands. */
#define SEND_FREQ_HZ     50   /* Default TX beacon rate; override per node via NVS
                                 "tx_hz". 20Hz is plenty for motion; 50Hz gives
                                 cleaner per-link SNR for breathing. With N TX nodes
                                 sharing one channel, keep N * rate roughly constant
                                 (e.g. 3 TX at ~33Hz) so you don't self-congest. */
#define MESH_PORT        5006
#define CMD_PORT         5008 /* config-over-air command listener */
#define MESH_MAGIC       "MESH"
#define FW_VERSION       "mesh-ota-1"
#define CONFIG_GAIN_CONTROL 1

static const char *TAG = "mesh_node";

static char     s_ssid[33] = {0};
static char     s_pass[65] = {0};
static char     s_pi_ip[16] = "192.168.1.100";  /* EDIT ME (or override via wifi_creds.h / NVS) */
static uint8_t  s_node_id = 0;
static uint8_t  s_my_mac[6] = {0};
static int      s_sock = -1;
static struct sockaddr_in s_pi_addr;
static volatile bool s_connected = false;
static bool     s_is_tx = false;
static uint8_t  s_tx_hz = SEND_FREQ_HZ;   /* effective beacon rate (NVS override) */
static int      s_role_cfg = -1;          /* -1 = auto (MAC), 0 = RX, 1 = TX */
static char     s_ota_url[160] = {0};

/* EDIT ME: last-2-bytes of the MAC of every node you want in the TX role. This is
 * only the FALLBACK — once you set the NVS "role" key over the air (see mesh_cfg.py)
 * that wins and you never need to touch this list again. Find a node's MAC in its
 * boot log ("mac=...") or with `esptool.py read_mac`. Anything not listed defaults
 * to RX. Start with 1-2 TX nodes placed centrally (see docs/DEPLOYMENT.md). */
static const uint8_t TX_SUFFIX[][2] = {
    {0x11, 0x11},   /* EXAMPLE — replace with your own node's MAC suffix */
    {0x22, 0x22},   /* EXAMPLE — replace with your own node's MAC suffix */
};
static bool mac_is_tx(const uint8_t *m) {
    for (size_t i = 0; i < sizeof(TX_SUFFIX) / sizeof(TX_SUFFIX[0]); i++)
        if (m[4] == TX_SUFFIX[i][0] && m[5] == TX_SUFFIX[i][1]) return true;
    return false;
}

/* ---- read WiFi creds + node_id + role/rate from NVS "csi_cfg" ---- */
static void load_nvs_cfg(void)
{
    nvs_handle_t h;
    if (nvs_open("csi_cfg", NVS_READONLY, &h) == ESP_OK) {
        size_t len = sizeof(s_ssid); nvs_get_str(h, "ssid", s_ssid, &len);
        len = sizeof(s_pass); nvs_get_str(h, "password", s_pass, &len);
        len = sizeof(s_pi_ip); nvs_get_str(h, "target_ip", s_pi_ip, &len);
        nvs_get_u8(h, "node_id", &s_node_id);
        uint8_t r;                                  /* role: 1=TX, 2=RX, else auto */
        if (nvs_get_u8(h, "role", &r) == ESP_OK)
            s_role_cfg = (r == 1) ? 1 : (r == 2) ? 0 : -1;
        uint8_t hz;                                 /* tx_hz: 1..100, else default */
        if (nvs_get_u8(h, "tx_hz", &hz) == ESP_OK && hz >= 1 && hz <= 100)
            s_tx_hz = hz;
        nvs_close(h);
    }
    if (s_ssid[0] == 0) {               /* NVS not provisioned -> local fallback */
        strncpy(s_ssid, WIFI_SSID_FALLBACK, sizeof(s_ssid) - 1);
        strncpy(s_pass, WIFI_PASS_FALLBACK, sizeof(s_pass) - 1);
        strncpy(s_pi_ip, PI_IP_FALLBACK, sizeof(s_pi_ip) - 1);
        ESP_LOGW(TAG, "using fallback creds (NVS not provisioned)");
    }
    ESP_LOGI(TAG, "cfg: ssid=%s pi=%s node_id=%u role_cfg=%d tx_hz=%u",
             s_ssid, s_pi_ip, s_node_id, s_role_cfg, s_tx_hz);
}

static void nvs_put_u8(const char *key, uint8_t v)
{
    nvs_handle_t h;
    if (nvs_open("csi_cfg", NVS_READWRITE, &h) == ESP_OK) {
        nvs_set_u8(h, key, v); nvs_commit(h); nvs_close(h);
    }
}

static void wifi_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        wifi_event_sta_disconnected_t *d = (wifi_event_sta_disconnected_t *)data;
        ESP_LOGW(TAG, "DISCONNECTED reason=%d", d ? d->reason : -1);
        s_connected = false;
        esp_wifi_connect();
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        s_connected = true;
        ESP_LOGI(TAG, "got IP, associated on ch%d", MESH_CHANNEL);
    }
}

static void wifi_init(void)
{
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, &wifi_event, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, &wifi_event, NULL));

    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));

    wifi_config_t wc = {0};
    strncpy((char *)wc.sta.ssid, s_ssid, sizeof(wc.sta.ssid) - 1);
    strncpy((char *)wc.sta.password, s_pass, sizeof(wc.sta.password) - 1);
    wc.sta.threshold.authmode = WIFI_AUTH_WPA_PSK;
    wc.sta.pmf_cfg.capable = true;      /* WPA2/WPA3-mixed routers -> PMF-capable (fixes disconnect reason 15) */
    wc.sta.pmf_cfg.required = false;
    wc.sta.scan_method = WIFI_FAST_SCAN;
    wc.sta.channel = MESH_CHANNEL;                 /* pin the scan to your fixed channel */
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wc));

    ESP_ERROR_CHECK(esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW_HT20));  /* match your router's bandwidth (HT20 is the safe default) */
    ESP_ERROR_CHECK(esp_wifi_start());
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
    esp_wifi_set_max_tx_power(84);   /* hardware max, ~20.5 dBm — always max, RX sensitivity is not adjustable */
    esp_wifi_get_mac(WIFI_IF_STA, s_my_mac);
}

/* ---- CSI on every received peer packet -> UDP to the server ---- */
static void csi_cb(void *ctx, wifi_csi_info_t *info)
{
    if (!info || !info->buf || s_sock < 0 || !s_connected) return;

    const wifi_pkt_rx_ctrl_t *rx = &info->rx_ctrl;
    float gain = 1.0f;
#if CONFIG_GAIN_CONTROL
    static int cnt = 0; uint8_t agc = 0; int8_t fftg = 0;
    esp_csi_gain_ctrl_get_rx_gain(rx, &agc, &fftg);
    if (cnt < 100) { esp_csi_gain_ctrl_record_rx_gain(agc, fftg); cnt++; }
    else if (cnt == 100) { cnt++; }
    esp_csi_gain_ctrl_get_gain_compensation(&gain, agc, fftg);
#endif
    int n = info->len; if (n > 512) n = 512;
    uint16_t g256 = (uint16_t)(gain * 256.0f);
    uint8_t pkt[4 + 1 + 6 + 6 + 1 + 1 + 2 + 2 + 512];
    int o = 0;
    memcpy(pkt + o, MESH_MAGIC, 4); o += 4;
    pkt[o++] = s_node_id;
    memcpy(pkt + o, s_my_mac, 6); o += 6;
    memcpy(pkt + o, info->mac, 6); o += 6;
    pkt[o++] = (uint8_t)rx->rssi;
    pkt[o++] = (uint8_t)rx->channel;
    memcpy(pkt + o, &g256, 2); o += 2;
    uint16_t clen = (uint16_t)n; memcpy(pkt + o, &clen, 2); o += 2;
    memcpy(pkt + o, info->buf, n); o += n;
    sendto(s_sock, pkt, o, 0, (struct sockaddr *)&s_pi_addr, sizeof(s_pi_addr));
}

static void csi_init(void)
{
    /* No promiscuous mode: it disturbs the STA association (flapping). The STA
     * receives the ESP-NOW broadcasts anyway, so the CSI callback fires without it. */
    wifi_csi_config_t c = {
        .lltf_en = true, .htltf_en = true, .stbc_htltf2_en = true,
        .ltf_merge_en = true, .channel_filter_en = true,
        .manu_scale = false, .shift = false,
    };
    ESP_ERROR_CHECK(esp_wifi_set_csi_config(&c));
    ESP_ERROR_CHECK(esp_wifi_set_csi_rx_cb(csi_cb, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_csi(true));
}

static void espnow_init(void)
{
    ESP_ERROR_CHECK(esp_now_init());
    esp_now_peer_info_t peer = {
        .channel = 0,               /* 0 = use current (associated) channel */
        .ifidx = WIFI_IF_STA, .encrypt = false,
        .peer_addr = {0xff,0xff,0xff,0xff,0xff,0xff},
    };
    ESP_ERROR_CHECK(esp_now_add_peer(&peer));
    esp_now_rate_config_t rc = { .phymode = WIFI_PHY_MODE_HT20,
                                 .rate = WIFI_PHY_RATE_MCS0_LGI, .ersu = false, .dcm = false };
    esp_now_set_peer_rate_config(peer.peer_addr, &rc);
}

static void broadcast_task(void *arg)
{
    const uint8_t bc[6] = {0xff,0xff,0xff,0xff,0xff,0xff};
    uint32_t seq = 0;
    while (1) {
        if (s_connected) esp_now_send(bc, (uint8_t *)&seq, sizeof(seq));
        seq++;
        vTaskDelay(pdMS_TO_TICKS(1000 / s_tx_hz));   /* rate from NVS (default 50) */
    }
}

/* ---- OTA: runs in its own task (large stack), reboots on success ---- */
static void ota_task(void *arg)
{
    ESP_LOGW(TAG, "OTA start from %s", s_ota_url);
    esp_http_client_config_t hc = { .url = s_ota_url, .timeout_ms = 20000,
                                    .keep_alive_enable = true };
    esp_https_ota_config_t oc = { .http_config = &hc };
    esp_err_t e = esp_https_ota(&oc);
    ESP_LOGW(TAG, "OTA result = %s", esp_err_to_name(e));
    if (e == ESP_OK) { vTaskDelay(pdMS_TO_TICKS(500)); esp_restart(); }
    vTaskDelete(NULL);
}

/* ---- config-over-air command listener on UDP :5008 ----
 * Plain-text one-line commands, reply is sent back to the sender:
 *   PING            -> "PONG mac=.. id=.. role=tx/rx hz=.. ver=.."
 *   ROLE tx|rx|auto -> persist role in NVS and reboot into it
 *   HZ <n>          -> persist beacon rate in NVS and reboot
 *   OTA <url>       -> pull a new image over HTTP(S) and reboot on success
 *   REBOOT          -> restart
 * Trust model: LAN only, no auth — keep :5008 off any untrusted network. */
static void cmd_task(void *arg)
{
    int s = socket(AF_INET, SOCK_DGRAM, 0);
    int bc = 1;
    setsockopt(s, SOL_SOCKET, SO_BROADCAST, &bc, sizeof(bc));  /* lwip needs this to accept broadcast */
    struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(CMD_PORT) };
    a.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(s, (struct sockaddr *)&a, sizeof(a)) < 0) { ESP_LOGE(TAG, "cmd bind failed"); vTaskDelete(NULL); }

    char buf[192], reply[256];
    struct sockaddr_in src; socklen_t sl;
    while (1) {
        sl = sizeof(src);
        int n = recvfrom(s, buf, sizeof(buf) - 1, 0, (struct sockaddr *)&src, &sl);
        if (n <= 0) continue;
        buf[n] = 0;

        if (!strncmp(buf, "PING", 4)) {
            snprintf(reply, sizeof(reply), "PONG mac=" MACSTR " id=%u role=%s hz=%u ver=%s",
                     MAC2STR(s_my_mac), s_node_id, s_is_tx ? "tx" : "rx", s_tx_hz, FW_VERSION);
        } else if (!strncmp(buf, "ROLE ", 5)) {
            uint8_t v = !strncmp(buf + 5, "tx", 2) ? 1 : !strncmp(buf + 5, "rx", 2) ? 2 : 0;
            nvs_put_u8("role", v);
            snprintf(reply, sizeof(reply), "OK role=%s reboot", v == 1 ? "tx" : v == 2 ? "rx" : "auto");
            sendto(s, reply, strlen(reply), 0, (struct sockaddr *)&src, sl);
            vTaskDelay(pdMS_TO_TICKS(300)); esp_restart();
        } else if (!strncmp(buf, "HZ ", 3)) {
            int hz = atoi(buf + 3); if (hz < 1) hz = 1; if (hz > 100) hz = 100;
            nvs_put_u8("tx_hz", (uint8_t)hz);
            snprintf(reply, sizeof(reply), "OK hz=%d reboot", hz);
            sendto(s, reply, strlen(reply), 0, (struct sockaddr *)&src, sl);
            vTaskDelay(pdMS_TO_TICKS(300)); esp_restart();
        } else if (!strncmp(buf, "OTA ", 4)) {
            strncpy(s_ota_url, buf + 4, sizeof(s_ota_url) - 1);
            snprintf(reply, sizeof(reply), "OTA start %s", s_ota_url);
            sendto(s, reply, strlen(reply), 0, (struct sockaddr *)&src, sl);
            xTaskCreate(ota_task, "ota", 8192, NULL, 5, NULL);
            continue;
        } else if (!strncmp(buf, "REBOOT", 6)) {
            snprintf(reply, sizeof(reply), "OK reboot");
            sendto(s, reply, strlen(reply), 0, (struct sockaddr *)&src, sl);
            vTaskDelay(pdMS_TO_TICKS(300)); esp_restart();
        } else {
            snprintf(reply, sizeof(reply), "ERR unknown '%s'", buf);
        }
        sendto(s, reply, strlen(reply), 0, (struct sockaddr *)&src, sl);
    }
}

/* ---- rollback: confirm an OTA image valid only after WiFi comes up ---- */
static void ota_selfcheck_task(void *arg)
{
    const esp_partition_t *run = esp_ota_get_running_partition();
    esp_ota_img_states_t st;
    if (esp_ota_get_state_partition(run, &st) == ESP_OK && st == ESP_OTA_IMG_PENDING_VERIFY) {
        for (int i = 0; i < 60 && !s_connected; i++) vTaskDelay(pdMS_TO_TICKS(500));  /* up to 30 s */
        if (s_connected) {
            esp_ota_mark_app_valid_cancel_rollback();
            ESP_LOGI(TAG, "OTA image confirmed (WiFi up)");
        } else {
            ESP_LOGE(TAG, "OTA selfcheck FAILED -> rollback");
            esp_ota_mark_app_invalid_rollback_and_reboot();
        }
    }
    vTaskDelete(NULL);
}

void app_main(void)
{
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase()); ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);

    load_nvs_cfg();
    wifi_init();

    /* role: NVS override wins, else fall back to the MAC-suffix list (old behavior) */
    s_is_tx = (s_role_cfg < 0) ? mac_is_tx(s_my_mac) : (s_role_cfg == 1);
    ESP_LOGI(TAG, "ROLE = %s (%s)  hz=%u  mac=" MACSTR,
             s_is_tx ? "TX" : "RX", s_role_cfg < 0 ? "auto/mac" : "nvs",
             s_tx_hz, MAC2STR(s_my_mac));

    espnow_init();

    if (!s_is_tx) {                 /* RX only: compute CSI + UDP uplink */
        csi_init();
        s_sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
        memset(&s_pi_addr, 0, sizeof(s_pi_addr));
        s_pi_addr.sin_family = AF_INET;
        s_pi_addr.sin_port = htons(MESH_PORT);
        inet_aton(s_pi_ip, &s_pi_addr.sin_addr);
    }

    ESP_LOGI(TAG, "bistatic node up: node_id=%u ch%d -> %s:%d  ver=%s",
             s_node_id, MESH_CHANNEL, s_pi_ip, MESH_PORT, FW_VERSION);

    if (s_is_tx)                    /* TX only: broadcast beacons */
        xTaskCreate(broadcast_task, "bcast", 3072, NULL, 4, NULL);

    xTaskCreate(cmd_task, "cmd", 4096, NULL, 4, NULL);            /* config-over-air */
    xTaskCreate(ota_selfcheck_task, "otachk", 3072, NULL, 3, NULL);
}
