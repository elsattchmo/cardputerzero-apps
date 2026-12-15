/* Wi-Fi as cydscreen expects of a CYD (README "Or over Wi-Fi"), through the ESP32-C6 (esp_hosted / esp_wifi_remote):
 * WIFI_SET saves the network and a pairing token (NVS "cydwifi"); the radio is on whenever a network is saved, not
 * kept off and the Wi-Fi switch (c6ota.c) is on; a TCP server on CYD_TCP_PORT takes one client that starts with the
 * token; mDNS names us cyd-xxxxxx and advertises _cydscreen._tcp; SCAN answers with SCAN_RESULT packets.
 * A network that isn't there is tried RETRY_FAST times back to back (~2.4 s each), then every RETRY_SLOW_S seconds.
 * SLEEP holds the station (wifi_cyd_hold): stopped, esp_wifi and esp_hosted kept, started again at the wake. */
#include "cyd.h"
#include "cydproto.h"
#include "vnc.h"
#include <string.h>
#include "esp_event.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_netif_net_stack.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "lwip/etharp.h"
#include "lwip/sockets.h"
#include "mdns.h"
#include "nvs.h"

static const char *TAG = "wifi";
static char ssid[33], pass[65], host[16];
static uint8_t token[CYD_TOKEN_LEN], keep_off;
static volatile int changed;   /* WIFI_SET since the C6 task last applied the network */
static int wifi_up, started, connected, client = -1, scan_link = -1;   /* wifi_up: esp_wifi_init done (C6 task) */
static esp_netif_t *sta;
static volatile int held;        /* SLEEP: the station stays stopped (C6 task) */
static volatile int tries;       /* joins failed in a row */
static esp_timer_handle_t retry_t;
static uint32_t sta_ip;
static int last_rssi, sample_due;
static int64_t last_sample;
/* Hotspot DHCP was ready at cp0 +74 s, with the P4 already at +82 s.
 * Leave room for the slower host, then taper off if it never appears. */
#define BOOT_JOIN_US 150000000LL
#define RETRY_FAST 5
#define RETRY_SLOW_S 30

static void load(void)
{
    nvs_handle_t h; size_t n;
    if (nvs_open("cydwifi", NVS_READONLY, &h) != ESP_OK) return;
    n = sizeof ssid; nvs_get_str(h, "ssid", ssid, &n);
    n = sizeof pass; nvs_get_str(h, "pass", pass, &n);
    n = sizeof token; nvs_get_blob(h, "token", token, &n);
    nvs_get_u8(h, "off", &keep_off);
    nvs_close(h);
}

/* the link waiting for the running scan, claimed by whoever answers it (scan_done or Wi-Fi off): answered once */
static int take_scan(void) { return __atomic_exchange_n(&scan_link, -1, __ATOMIC_SEQ_CST); }

static void scan_done(void)
{
    int l = take_scan();
    uint16_t n = 0;
    esp_wifi_scan_get_ap_num(&n);
    wifi_ap_record_t *r = n ? calloc(n, sizeof *r) : NULL;
    if (r) esp_wifi_scan_get_ap_records(&n, r);
    /* as the CYD: pass 0 counts the packets, pass 1 sends them; each network 10 bytes + its SSID */
    uint8_t a[CYD_MAX_REPLY];
    int packets = 0;
    for (int pass_ = 0; pass_ < 2; pass_++) {
        int len = 3, idx = 0;
        for (int i = 0; i <= n; i++) {
            size_t sl = i < n ? strnlen((const char *)r[i].ssid, 32) : 0;
            if (i == n || len + 10 + sl > sizeof a) {
                if (pass_ && l >= 0) {
                    a[0] = CYD_SCAN_WIFI; a[1] = (uint8_t)idx; a[2] = (uint8_t)packets;
                    cyd_send_unasked(l, CYD_SCAN_RESULT, a, (uint16_t)len);
                }
                idx++; len = 3;
                if (i == n) break;
            }
            if (pass_) {
                memcpy(a + len, r[i].bssid, 6);
                a[len + 6] = (uint8_t)r[i].rssi; a[len + 7] = r[i].primary; a[len + 8] = r[i].authmode; a[len + 9] = (uint8_t)sl;
                memcpy(a + len + 10, r[i].ssid, sl);
            }
            len += 10 + sl;
        }
        packets = idx;
    }
    free(r);
    if (!ssid[0] || keep_off || held) { esp_wifi_stop(); started = 0; }   /* the radio was on for the scan only */
}

static void on_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    (void)arg;
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) { if (ssid[0] && !keep_off && !held) esp_wifi_connect(); }
    else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        connected = 0;
        __atomic_store_n(&sta_ip, 0, __ATOMIC_RELEASE);
        __atomic_store_n(&last_rssi, 0, __ATOMIC_RELEASE);
        if (!started || !ssid[0] || keep_off || held) return;
        /* The paired hotspot may itself still be booting. Keep trying while
         * the AP is absent, without hammering a network refusing authentication. */
        int reason = data ? ((wifi_event_sta_disconnected_t *)data)->reason : 0;
        int boot = esp_timer_get_time() < BOOT_JOIN_US;
        if (++tries < RETRY_FAST || (boot && reason == WIFI_REASON_NO_AP_FOUND)) {
            if (esp_wifi_connect() == ESP_OK) return;
        }
        /* Only transient association failures get a short timer. */
        int delay = boot && (reason == WIFI_REASON_NO_AP_FOUND || reason == WIFI_REASON_BEACON_TIMEOUT ||
                             reason == WIFI_REASON_ASSOC_FAIL) ? 3 : RETRY_SLOW_S;
        if (tries == RETRY_FAST || delay == RETRY_SLOW_S)
            ESP_LOGW(TAG, "join attempt %d failed (%d), retry in %d s", tries, reason, delay);
        esp_timer_stop(retry_t);
        esp_timer_start_once(retry_t, delay * 1000000LL);
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_SCAN_DONE) scan_done();
    else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        esp_timer_stop(retry_t);
        __atomic_store_n(&sta_ip, ((ip_event_got_ip_t *)data)->ip_info.ip.addr, __ATOMIC_RELEASE);
        connected = 1; tries = 0;
        __atomic_store_n(&sample_due, 1, __ATOMIC_RELEASE);
        radio_apply();
        ESP_LOGI(TAG, "joined '%s' as %s.local, " IPSTR, ssid, host, IP2STR(&((ip_event_got_ip_t *)data)->ip_info.ip));
    }
}

int wifi_tcp_send(const uint8_t *p, size_t n)
{
    int fd = client;
    while (n && fd >= 0) {
        int w = send(fd, p, n, 0);
        if (w <= 0) { if (client == fd) { client = -1; shutdown(fd, SHUT_RDWR); } return -1; }   /* 300 ms: drop it */
        p += w; n -= (size_t)w;
    }
    return fd < 0 ? -1 : 0;
}

static int token_ok(const uint8_t *t)   /* constant time: a wrong guess learns nothing from how long it took */
{
    uint8_t d = 0;
    for (int i = 0; i < CYD_TOKEN_LEN; i++) d |= t[i] ^ token[i];
    return d == 0;
}

/* C6 task owns the power-save RPCs. A cast and a display stream can overlap. */
static int display_fast, cast_fast, ps_off;
static void update_power_save(int on);

static void display_streaming(int on)
{
    if (__atomic_exchange_n(&display_fast, on, __ATOMIC_ACQ_REL) != on) radio_apply();
}

static void server_task(void *arg)
{
    (void)arg;
    int ls = socket(AF_INET, SOCK_STREAM, 0), one = 1;
    setsockopt(ls, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(CYD_TCP_PORT), .sin_addr.s_addr = htonl(INADDR_ANY) };
    bind(ls, (struct sockaddr *)&a, sizeof a);
    listen(ls, 1);
    static uint8_t buf[16384];
    for (;;) {
        int fd = accept(ls, NULL, NULL);
        if (fd < 0) { vTaskDelay(pdMS_TO_TICKS(100)); continue; }
        struct timeval tv = { .tv_sec = 3 }, stv = { .tv_usec = 300000 };   /* 3 s idle drops it, as the CYD */
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &stv, sizeof stv);
        setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
        uint8_t t[CYD_TOKEN_LEN]; int got = 0;
        while (got < CYD_TOKEN_LEN) { int r = recv(fd, t + got, CYD_TOKEN_LEN - got, 0); if (r <= 0) break; got += r; }
        if (got != CYD_TOKEN_LEN || !token_ok(t)) { close(fd); continue; }
        if (client >= 0) { shutdown(client, SHUT_RDWR); }
        client = fd;
        cyd_link_up(CYD_L_TCP);
        int64_t last_picture = 0;
        for (;;) {
            int r = recv(fd, buf, sizeof buf, 0);
            if (r <= 0) break;
            /* Only authenticated bulk traffic holds the modem awake. Idle
             * sessions send a heartbeat each second or time out at 3 s. */
            int64_t now = esp_timer_get_time();
            if (r >= 1024) last_picture = now;
            display_streaming(last_picture && now - last_picture < 2500000);
            cyd_rx(CYD_L_TCP, 0, buf, (size_t)r);
        }
        display_streaming(0);
        if (client == fd) client = -1;
        close(fd);
        cyd_link_down(CYD_L_TCP);
    }
}

static int ensure_init(void)   /* the C6 task; again after each Wi-Fi off (esp_wifi_deinit) */
{
    if (wifi_up) return 0;
    scan_link = -1;   /* nothing scans before this */
    if (!sta) {
        esp_netif_init();
        esp_event_loop_create_default();
        sta = esp_netif_create_default_wifi_sta();
    }
    wifi_init_config_t ic = WIFI_INIT_CONFIG_DEFAULT();
    if (esp_wifi_init(&ic) != ESP_OK) { ESP_LOGE(TAG, "esp_wifi_init failed (is the C6 answering?)"); return -1; }
    esp_wifi_set_mode(WIFI_MODE_STA);
    wifi_up = 1;
    if (host[0]) return 0;   /* the rest once per boot */
    esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_event, NULL);
    esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_event, NULL);
    uint8_t mac[6] = { 0 };
    esp_wifi_get_mac(WIFI_IF_STA, mac);
    snprintf(host, sizeof host, "cyd-%02x%02x%02x", mac[3], mac[4], mac[5]);
    esp_netif_set_hostname(sta, host);
    if (mdns_init() == ESP_OK) {
        mdns_hostname_set(host);
        mdns_service_add(NULL, "_cydscreen", "_tcp", CYD_TCP_PORT, NULL, 0);
    }
    xTaskCreate(server_task, "cyd_tcp", 24576, NULL, 5, NULL);   /* runs the protocol: tinfl needs ~11 KB of stack */
    return 0;
}

static void retry(void *arg) { (void)arg; changed = 1; radio_apply(); }   /* esp_timer's task: never an RPC here */

static void apply(void)
{
    esp_timer_stop(retry_t);   /* this is the join (or the stop) a pending retry would have made */
    if (!ssid[0] || keep_off || held) {
        if (started && scan_link < 0) { esp_wifi_stop(); started = 0; connected = 0; }
        return;
    }
    wifi_config_t wc = { 0 };
    memcpy(wc.sta.ssid, ssid, strlen(ssid));
    memcpy(wc.sta.password, pass, strlen(pass));
    if (started) esp_wifi_disconnect();
    esp_wifi_set_config(WIFI_IF_STA, &wc);
    if (!started) { esp_wifi_start(); started = 1; } else esp_wifi_connect();
}

void wifi_cyd_init(void)
{
    load();
    esp_timer_create_args_t ta = { .callback = retry, .name = "wifi_retry" };
    esp_timer_create(&ta, &retry_t);
}

static void end_link(void)   /* the Wi-Fi link ends (server_task sees it and links down); a running scan answers */
{
    if (client >= 0) shutdown(client, SHUT_RDWR);
    int l = take_scan();
    if (l >= 0) {   /* a scan that won't finish: a failed one (count 0), as the CYD reports it */
        uint8_t a[3] = { CYD_SCAN_WIFI, 0, 0 };
        cyd_send_unasked(l, CYD_SCAN_RESULT, a, sizeof a);
    }
}

void wifi_cyd_hold(int h)
{
    if (held == h) return;
    held = h;
    if (!wifi_up) return;   /* ensure_init / apply see `held` when Wi-Fi comes on */
    if (!h) { tries = 0; apply(); return; }
    end_link();
    apply();   /* held: stops the station */
}

void wifi_cyd_radio(int on)
{
    if (on) {
        if (wifi_up && !changed) return;   /* e.g. the Bluetooth switch: the network stays joined */
        changed = 0;
        if (!ensure_init()) apply();
        return;
    }
    if (!wifi_up) { if (client >= 0) shutdown(client, SHUT_RDWR); return; }
    end_link();
    esp_timer_stop(retry_t);
    started = connected = 0;   /* first: the disconnect event mustn't reconnect */
    esp_wifi_disconnect();
    esp_wifi_stop();
    esp_wifi_deinit();
    wifi_up = ps_off = 0;
    ESP_LOGI(TAG, "Wi-Fi off");
}

int wifi_cyd_set(const uint8_t *p, uint16_t len)
{
    /* u8 ssid_len, ssid, u8 pass_len, pass, token[16], [u8 flags: KEEP_OFF] */
    uint16_t k = 0;
    if (len < 1) return CYD_E_LENGTH;
    uint8_t sl = p[k++];
    if (sl > 32 || k + sl + 1 > len) return CYD_E_LENGTH;
    const uint8_t *s = p + k; k += sl;
    uint8_t pl = p[k++];
    if (pl > 64 || k + pl + CYD_TOKEN_LEN > len) return CYD_E_LENGTH;
    const uint8_t *pw = p + k; k += pl;
    const uint8_t *tk = p + k; k += CYD_TOKEN_LEN;
    uint8_t off = k < len ? (p[k] & 1) : 0;
    if (strlen(ssid) == sl && !memcmp(ssid, s, sl) && strlen(pass) == pl && !memcmp(pass, pw, pl) &&
        !memcmp(token, tk, CYD_TOKEN_LEN) && keep_off == off)
        return 0;   /* the host re-sends it at every link: no flash write, the network stays joined */
    memcpy(ssid, s, sl); ssid[sl] = 0;
    memcpy(pass, pw, pl); pass[pl] = 0;
    memcpy(token, tk, CYD_TOKEN_LEN);
    keep_off = off;
    nvs_handle_t h;
    if (nvs_open("cydwifi", NVS_READWRITE, &h) == ESP_OK) {
        nvs_set_str(h, "ssid", ssid); nvs_set_str(h, "pass", pass); nvs_set_blob(h, "token", token, sizeof token);
        nvs_set_u8(h, "off", keep_off); nvs_commit(h); nvs_close(h);
    }
    ESP_LOGI(TAG, "network '%s' saved%s", ssid, keep_off ? ", radio kept off" : "");
    tries = 0;
    changed = 1;
    radio_apply();   /* the C6 task joins it, when the Wi-Fi switch is on and the C6 is up */
    return 0;
}

/* Only the C6 task makes this RPC. A slow radio must not hold cyd_rx's
 * protocol mutex and stall both USB and the Wi-Fi display. */
void wifi_cyd_sample(void)
{
    if (started && connected)
        update_power_save(__atomic_load_n(&display_fast, __ATOMIC_ACQUIRE) ||
                          __atomic_load_n(&cast_fast, __ATOMIC_ACQUIRE));
    if (!__atomic_exchange_n(&sample_due, 0, __ATOMIC_ACQ_REL) || !connected || !started) return;
    wifi_ap_record_t ap;
    if (esp_wifi_sta_get_ap_info(&ap) == ESP_OK && connected)
        __atomic_store_n(&last_rssi, ap.rssi, __ATOMIC_RELEASE);
}

uint16_t wifi_cyd_info(uint8_t *a)
{
    uint16_t n = 0;
    uint32_t ip = __atomic_load_n(&sta_ip, __ATOMIC_ACQUIRE);
    int on = started && ssid[0] && !keep_off, up = on && connected && ip;
    if (!up) ip = 0;
    int8_t rssi = up ? __atomic_load_n(&last_rssi, __ATOMIC_ACQUIRE) : 0;
    int64_t now = esp_timer_get_time();
    if (up && now - last_sample >= 5000000) {
        last_sample = now;
        __atomic_store_n(&sample_due, 1, __ATOMIC_RELEASE);
        radio_apply();
    }
    a[n++] = !on ? CYD_WIFI_OFF : up ? CYD_WIFI_CONNECTED : CYD_WIFI_CONNECTING;
    memcpy(a + n, &ip, 4); n += 4;   /* network order, as IPAddress's bytes */
    a[n++] = (uint8_t)rssi;
    size_t sl = strlen(ssid), hl = on ? strlen(host) : 0;
    a[n++] = (uint8_t)sl; memcpy(a + n, ssid, sl); n += sl;
    a[n++] = (uint8_t)hl; memcpy(a + n, host, hl); n += hl;
    return n;
}

int wifi_cyd_scan(int link, uint16_t ms)
{
    if (!wifi_up) return CYD_E_RANGE;   /* the Wi-Fi switch off, or the C6 not up (yet); held (just woken): scan_done
                                         * stops the radio again if the hold is still on */
    tries = 0;   /* someone is looking for networks: the next failed join retries at once again */
    if (scan_link >= 0) { scan_link = link; return 0; }   /* the running one answers this one too */
    if (!started) { esp_wifi_start(); started = 1; }
    wifi_scan_config_t sc = { .show_hidden = false, .scan_type = WIFI_SCAN_TYPE_ACTIVE,
                              .scan_time.active = { .min = ms / 2, .max = ms } };
    scan_link = link;   /* before the start: a Wi-Fi off from now on answers it */
    if (esp_wifi_scan_start(&sc, false) != ESP_OK) { take_scan(); return CYD_E_RANGE; }
    return 0;
}

/* ---- for the VNC viewer ---- */
int wifi_cyd_vnc_why(void)
{
    if (!radio_wifi_on() || keep_off) return CYD_VNC_W_WIFI_OFF;
    if (!ssid[0]) return CYD_VNC_W_WIFI_UNSET;
    return connected ? 0 : CYD_VNC_W_NOT_JOINED;
}

/* a cast connecting or ON: power save off (modem sleep holds each reply up to a beacon interval: 4-97 ms pings), the
 * mode before it back at the end. A refusal (e.g. the C6's Bluetooth coexistence needs power save) leaves it on */
static wifi_ps_type_t ps_was;
void wifi_cyd_fast(int on)
{
    if (__atomic_exchange_n(&cast_fast, on, __ATOMIC_ACQ_REL) != on) radio_apply();
}

static void update_power_save(int on)
{
    if (on == ps_off) return;
    esp_err_t e;
    if (on) {
        if ((e = esp_wifi_get_ps(&ps_was)) == ESP_OK) e = esp_wifi_set_ps(WIFI_PS_NONE);
        if (e != ESP_OK) { ESP_LOGW(TAG, "stream: Wi-Fi power save stays on (%s)", esp_err_to_name(e)); return; }
        ps_off = 1;
        ESP_LOGI(TAG, "stream: Wi-Fi power save off (was mode %d)", (int)ps_was);
        return;
    }
    ps_off = 0;
    e = esp_wifi_set_ps(ps_was);   /* Wi-Fi switched off meanwhile: it fails, and the next start has the default anyway */
    ESP_LOGI(TAG, "stream idle: Wi-Fi power save back to mode %d (%s)", (int)ps_was, esp_err_to_name(e));
}

/* an incoming cast's peer (vnc.c's take, just after its accept: the TCP handshake resolved its MAC if it is on this
 * network). Its address the gateway (cp0's hotspot 10.77.0.1 relaying a cast from beyond it): 1; no ARP entry: -1 */
typedef struct { uint32_t ip; uint8_t mac[6]; int r; } peer_q;

static esp_err_t peer_find(void *ctx)   /* in lwIP's task (esp_netif_tcpip_exec): the ARP table is its own */
{
    peer_q *q = ctx;
    struct netif *n = esp_netif_get_netif_impl(sta);
    ip4_addr_t a = { .addr = q->ip };
    struct eth_addr *e = NULL; const ip4_addr_t *ip = NULL;
    if (n && etharp_find_addr(n, &a, &e, &ip) >= 0 && e) { memcpy(q->mac, e->addr, 6); q->r = 0; }
    return ESP_OK;
}

int wifi_cyd_peer(uint32_t ip, uint8_t mac[6])
{
    esp_netif_ip_info_t i = { 0 };
    if (!sta || esp_netif_get_ip_info(sta, &i) != ESP_OK) return -1;
    if (ip == i.gw.addr) return 1;
    peer_q q = { .ip = ip, .r = -1 };
    if (esp_netif_tcpip_exec(peer_find, &q) != ESP_OK || q.r) return -1;
    memcpy(mac, q.mac, 6);
    return 0;
}

static int vnc_scanning, vnc_scan_link;
static uint16_t vnc_scan_ms;

static void vnc_scan_task(void *arg)   /* VNC_SCAN: an mDNS _rfb._tcp browse, one VNC_RESULT per IPv4 answer, then VNC_DONE */
{
    (void)arg;
    int l = vnc_scan_link;
    uint16_t n = 0;
    mdns_result_t *r = NULL;
    if (mdns_query_ptr("_rfb", "_tcp", vnc_scan_ms, 32, &r) == ESP_OK) {
        uint8_t a[140];
        for (mdns_result_t *i = r; i && n < 32; i = i->next)
            for (mdns_ip_addr_t *ad = i->addr; ad; ad = ad->next)
                if (ad->addr.type == ESP_IPADDR_TYPE_V4) {
                    cyd_send_unasked(l, CYD_VNC_RESULT, a, vnc_result_pack(a, (const uint8_t *)&ad->addr.u_addr.ip4.addr, i->port,
                                                                            i->instance_name, i->hostname));
                    n++;
                    break;
                }
        mdns_query_results_free(r);
    }
    uint8_t d[2] = { n & 0xFF, n >> 8 };
    cyd_send_unasked(l, CYD_VNC_DONE, d, sizeof d);
    __atomic_store_n(&vnc_scanning, 0, __ATOMIC_SEQ_CST);
    vTaskDelete(NULL);
}

int wifi_cyd_vnc_scan(int link, uint16_t ms)
{
    if (wifi_cyd_vnc_why() || __atomic_exchange_n(&vnc_scanning, 1, __ATOMIC_SEQ_CST)) return CYD_E_RANGE;
    vnc_scan_link = link; vnc_scan_ms = ms;
    if (xTaskCreate(vnc_scan_task, "vnc_scan", 4096, NULL, 4, NULL) != pdPASS) {
        __atomic_store_n(&vnc_scanning, 0, __ATOMIC_SEQ_CST);
        return CYD_E_RANGE;
    }
    return 0;
}
