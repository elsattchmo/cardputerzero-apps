/* A BLE scan's results (BLE_SCAN): each advertiser once, by MAC (the strongest RSSI, the latest name, the
 * manufacturer's company id), at most BLESCAN_MAX; sent as BLE_RESULT packets when the scan ends, then BLE_DONE.
 * No NimBLE here: ble.c feeds it the raw advertising data, p4sim a fake scan. */
#include "cyd.h"
#include "cydproto.h"
#include <string.h>

#define NAME_MAX_ 32

typedef struct {
    uint8_t mac[6], type, name_len;   /* mac: most significant byte first, as it is written */
    int8_t rssi;
    uint16_t company;                 /* 0xFFFF none */
    char name[NAME_MAX_];
} dev_t_;

static dev_t_ devs[BLESCAN_MAX];
#define IDLE (-1)
#define SENDING (-2)   /* the results are going out: the table is still read, no new scan yet */
static int ndev, scan_link = IDLE;   /* scan_link: the link waiting for the running scan, or IDLE / SENDING */

int blescan_running(void) { return __atomic_load_n(&scan_link, __ATOMIC_SEQ_CST) >= 0; }
void blescan_cancel(void) { __atomic_store_n(&scan_link, IDLE, __ATOMIC_SEQ_CST); }   /* the scan didn't start */

int blescan_begin(int link)   /* -1: a scan is running or its results are still going out */
{
    int idle = IDLE;
    if (!__atomic_compare_exchange_n(&scan_link, &idle, link, 0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST)) return -1;
    ndev = 0;   /* before the scan starts (the caller starts it after this) */
    return 0;
}

void blescan_seen(const uint8_t mac[6], uint8_t type, int8_t rssi, const uint8_t *ad, uint8_t len)
{
    if (!blescan_running()) return;   /* a report that came in after the end */
    int i;
    for (i = 0; i < ndev && (memcmp(devs[i].mac, mac, 6) || devs[i].type != type); i++) {}
    if (i == ndev) {
        if (ndev == BLESCAN_MAX || rssi == 127) return;   /* 127: no RSSI; a device is kept once it has a real one */
        dev_t_ *d = &devs[ndev++];
        memcpy(d->mac, mac, 6); d->type = type; d->rssi = rssi; d->company = 0xFFFF; d->name_len = 0;
    }
    dev_t_ *d = &devs[i];
    if (rssi != 127 && rssi > d->rssi) d->rssi = rssi;
    /* AD structures: u8 length (type + data), u8 type, data */
    for (uint16_t k = 0; k + 1 < len && ad[k];) {
        uint8_t n = ad[k], t = ad[k + 1];
        if (k + 1 + n > len) break;   /* a truncated one: the rest is junk */
        const uint8_t *v = ad + k + 2;
        uint8_t vl = n - 1;
        if ((t == 0x08 || t == 0x09) && vl) {   /* shortened / complete local name; an empty one keeps the earlier name */
            d->name_len = vl < NAME_MAX_ ? vl : NAME_MAX_;
            memcpy(d->name, v, d->name_len);
        } else if (t == 0xFF && vl >= 2) d->company = (uint16_t)(v[0] | v[1] << 8);   /* manufacturer data: company id */
        k += 1 + n;
    }
}

void blescan_end(void)
{
    int l = __atomic_load_n(&scan_link, __ATOMIC_SEQ_CST);
    do {   /* claimed once: the scan's end, Bluetooth off or a host reset */
        if (l < 0) return;
    } while (!__atomic_compare_exchange_n(&scan_link, &l, SENDING, 0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST));
    int n = ndev;
    for (int i = 0; i < n; i++) {
        const dev_t_ *d = &devs[i];
        uint8_t a[11 + NAME_MAX_];
        memcpy(a, d->mac, 6);
        a[6] = d->type; a[7] = (uint8_t)d->rssi; a[8] = (uint8_t)d->company; a[9] = (uint8_t)(d->company >> 8);
        a[10] = d->name_len;
        memcpy(a + 11, d->name, d->name_len);
        cyd_send_unasked(l, CYD_BLE_RESULT, a, (uint16_t)(11 + d->name_len));
    }
    uint8_t c[2] = { (uint8_t)n, (uint8_t)(n >> 8) };
    cyd_send_unasked(l, CYD_BLE_DONE, c, 2);
    __atomic_store_n(&scan_link, IDLE, __ATOMIC_SEQ_CST);   /* only now: a new scan may reuse the table */
}
