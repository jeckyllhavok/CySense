/*
 * Bistatic mesh node — ONE firmware image for every node in the mesh. Each node
 * determines its own role (TX or RX) at boot by checking its own MAC against
 * TX_SUFFIX below, so you flash the identical binary everywhere.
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
#include "esp_csi_gain_ctrl.h"
#include "wifi_creds.h"

#define MESH_CHANNEL     11   /* Fixed WiFi channel all nodes associate on. Pick the
                                 channel your home router actually uses (check both
                                 bands/APs if you have a mesh router) and disable
                                 router auto-channel — a channel mismatch between
                                 nodes silently splits your mesh into deaf islands. */
#define SEND_FREQ_HZ     50   /* TX beacon rate. 20Hz is plenty for motion; 50Hz
                                 gives cleaner per-link SNR for breathing detection. */
#define MESH_PORT        5006
#define MESH_MAGIC       "MESH"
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
static bool s_is_tx = false;

/* EDIT ME: last-2-bytes of the MAC of every node you want in the TX role.
 * Find a node's MAC by flashing it once and reading the boot log ("mac=..."),
 * or with `esptool.py read_mac`. Everything not listed here defaults to RX.
 * Start with 1-2 TX nodes placed centrally / near the zones you care about
 * most (see docs/DEPLOYMENT.md on placing TX/RX pairs across a still-zone). */
static const uint8_t TX_SUFFIX[][2] = {
    {0x11, 0x11},   /* EXAMPLE — replace with your own node's MAC suffix */
    {0x22, 0x22},   /* EXAMPLE — replace with your own node's MAC suffix */
};
static bool mac_is_tx(const uint8_t *m) {
    for (size_t i = 0; i < sizeof(TX_SUFFIX) / sizeof(TX_SUFFIX[0]); i++)
        if (m[4] == TX_SUFFIX[i][0] && m[5] == TX_SUFFIX[i][1]) return true;
    return false;
}

/* ---- read WiFi creds + node_id from NVS "csi_cfg" (no secrets in source) ---- */
static void load_nvs_cfg(void)
{
    nvs_handle_t h;
    if (nvs_open("csi_cfg", NVS_READONLY, &h) == ESP_OK) {
        size_t len = sizeof(s_ssid); nvs_get_str(h, "ssid", s_ssid, &len);
        len = sizeof(s_pass); nvs_get_str(h, "password", s_pass, &len);
        len = sizeof(s_pi_ip); nvs_get_str(h, "target_ip", s_pi_ip, &len);
        nvs_get_u8(h, "node_id", &s_node_id);
        nvs_close(h);
    }
    if (s_ssid[0] == 0) {               /* NVS not provisioned -> local fallback */
        strncpy(s_ssid, WIFI_SSID_FALLBACK, sizeof(s_ssid) - 1);
        strncpy(s_pass, WIFI_PASS_FALLBACK, sizeof(s_pass) - 1);
        strncpy(s_pi_ip, PI_IP_FALLBACK, sizeof(s_pi_ip) - 1);
        ESP_LOGW(TAG, "using fallback creds (NVS not provisioned)");
    }
    ESP_LOGI(TAG, "cfg: ssid=%s pi=%s node_id=%u", s_ssid, s_pi_ip, s_node_id);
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
    wc.sta.pmf_cfg.capable = true;      /* WPA2/WPA3-mixed FritzBox -> PMF-fähig (reason-15-fix) */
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

/* ---- CSI on every received peer packet -> UDP to Pi ---- */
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
    /* KEIN promiscuous: stört die STA-Assoziation (Flapping). ESP-NOW-Broadcasts
     * empfängt die STA ohnehin -> CSI-Callback feuert auch ohne promiscuous. */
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
        vTaskDelay(pdMS_TO_TICKS(1000 / SEND_FREQ_HZ));
    }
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

    s_is_tx = mac_is_tx(s_my_mac);
    ESP_LOGI(TAG, "ROLE = %s  mac=" MACSTR,
             s_is_tx ? "TX (Sender 50Hz, max Power)" : "RX (Empfaenger -> Pi)",
             MAC2STR(s_my_mac));

    espnow_init();

    if (!s_is_tx) {                 /* nur Empfaenger: CSI berechnen + UDP-Uplink */
        csi_init();
        s_sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
        memset(&s_pi_addr, 0, sizeof(s_pi_addr));
        s_pi_addr.sin_family = AF_INET;
        s_pi_addr.sin_port = htons(MESH_PORT);
        inet_aton(s_pi_ip, &s_pi_addr.sin_addr);
    }

    ESP_LOGI(TAG, "bistatic node up: node_id=%u ch%d -> %s:%d",
             s_node_id, MESH_CHANNEL, s_pi_ip, MESH_PORT);

    if (s_is_tx)                    /* nur Sender broadcasten */
        xTaskCreate(broadcast_task, "bcast", 3072, NULL, 4, NULL);
}
