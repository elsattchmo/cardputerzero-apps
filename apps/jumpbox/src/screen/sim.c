/* --demo: saved Wi-Fi networks with a "via" network, a Tailscale daemon and the ports, simulated in-process.
 * No real network code: this is the behaviour the screens show, for review in the simulator. */
#define _DEFAULT_SOURCE
#include "app.h"

#include <stdio.h>
#include <string.h>

#define JOIN_S 2.0      /* a Wi-Fi join */
#define TS_UP_S 1.5     /* Tailscale comes up */
#define TS_WAIT_S 8.0   /* the sequence waits this long for Tailscale, then stays on via */

int sim_find(const sim_t *s, const char *name)
{
    for (int i = 0; i < s->n_saved; i++)
        if (!strcmp(s->saved[i].name, name)) return i;
    return -1;
}

static void net(sim_net_t *n, const char *name, const char *via, int level, const char *seen)
{
    snprintf(n->name, sizeof n->name, "%s", name);
    snprintf(n->via, sizeof n->via, "%s", via);
    n->level = level;
    snprintf(n->seen, sizeof n->seen, "%s", seen);
}

void sim_demo(sim_t *s)
{
    memset(s, 0, sizeof *s);
    net(&s->saved[0], "Phone", "", 3, "in range");
    net(&s->saved[1], "Work-Corp", "Phone", 2, "in range");
    net(&s->saved[2], "Home", "", -1, "3 d ago");
    net(&s->saved[3], "Site-Mast-2", "", 1, "in range");
    s->n_saved = 4;
    net(&s->scan[0], "Cafe-Guest", "", 2, "in range");
    net(&s->scan[1], "DIRECT-printer", "", 1, "in range");
    s->scan[1].secure = 1;
    s->n_scan = 2;
    s->joined = 0;
    s->ts = TS_UP;
    snprintf(s->ts_addr, sizeof s->ts_addr, "100.64.0.2");
    snprintf(s->tailnet, sizeof s->tailnet, "example-tailnet.ts.net");
    static const struct { const char *n, *a; int on; } peers[] = {
        {"phone", "100.64.0.5", 1}, {"laptop", "100.64.0.3", 0}, {"site-nvr", "100.64.0.7", 1}};
    for (int i = 0; i < 3; i++) {
        snprintf(s->peer[i].name, sizeof s->peer[i].name, "%s", peers[i].n);
        snprintf(s->peer[i].addr, sizeof s->peer[i].addr, "%s", peers[i].a);
        s->peer[i].online = peers[i].on;
    }
    s->n_peer = 3;
    sim_ports(s, 0);
}

static void ts_start(sim_t *s, double now)
{
    if (s->ts == TS_UP || s->ts == TS_STARTING) return;
    s->ts = TS_STARTING;
    s->ts_at = now + TS_UP_S;
}

void sim_tick(sim_t *s, double now)
{
    if (s->ts == TS_STARTING && now >= s->ts_at) s->ts = s->ts_broken ? TS_FAULT : TS_UP;
    if (s->seq == SEQ_VIA && now >= s->seq_at) {
        s->joined = s->seq_via;
        ts_start(s, now);
        s->seq = SEQ_TS;
        s->seq_at = now + TS_WAIT_S;
    }
    if (s->seq == SEQ_TS && s->ts == TS_UP) {
        s->seq = SEQ_TARGET;
        s->seq_at = now + JOIN_S;
    } else if (s->seq == SEQ_TS && (s->ts == TS_FAULT || now >= s->seq_at)) {   /* fall back: stay on via */
        s->seq = SEQ_IDLE;
        snprintf(s->note, sizeof s->note, "No Tailscale: stayed on %.32s", s->saved[s->seq_via].name);
    }
    if (s->seq == SEQ_TARGET && now >= s->seq_at) {
        s->joined = s->seq_to;
        s->seq = SEQ_IDLE;
        snprintf(s->note, sizeof s->note, "Joined %.32s", s->saved[s->seq_to].name);
    }
}

/* the ctl lines jumpboxd takes, names as ctl words (a password after "wifi add" is accepted and ignored) */
int sim_cmd(sim_t *s, double now, const char *line, char *r, size_t n)
{
    char a[8] = "", b[8] = "", name[40] = "", via[64] = "";
    const char *p = line;
    if (ctl_word(&p, a, sizeof a) && ctl_word(&p, b, sizeof b) && ctl_word(&p, name, sizeof name))
        ctl_word(&p, via, sizeof via);
    int i = sim_find(s, name);
    r[0] = 0;
    if (!strcmp(a, "ts") && (!strcmp(b, "up") || !strcmp(b, "down"))) {
        if (b[0] == 'u') ts_start(s, now);
        else s->ts = TS_OFF;
        return 0;
    }
    if (strcmp(a, "wifi")) return snprintf(r, n, "unknown command"), -1;
    if (!strcmp(b, "add")) {
        if (!name[0] || strlen(name) > 32) return snprintf(r, n, "name: 1-32 characters"), -1;
        if (i >= 0) return snprintf(r, n, "%s is saved already", name), -1;
        if (s->n_saved >= SIM_MAX) return snprintf(r, n, "%d networks saved: forget one first", SIM_MAX), -1;
        sim_net_t *t = &s->saved[s->n_saved++];
        net(t, name, "", -1, "not seen yet");
        for (int j = 0; j < s->n_scan; j++)
            if (!strcmp(s->scan[j].name, name)) {   /* from the scan: in range; drop it from the scan list */
                *t = s->scan[j];
                memmove(&s->scan[j], &s->scan[j + 1], (size_t)(--s->n_scan - j) * sizeof *s->scan);
                break;
            }
        return 0;
    }
    if (i < 0) return snprintf(r, n, "no saved network %s", name), -1;
    if (s->seq != SEQ_IDLE) return snprintf(r, n, "busy connecting: wait"), -1;
    if (!strcmp(b, "connect")) {
        int v = s->saved[i].via[0] ? sim_find(s, s->saved[i].via) : -1;
        if (s->saved[i].level < 0) return snprintf(r, n, "%s is not in range", name), -1;
        if (v >= 0 && s->saved[v].level < 0) return snprintf(r, n, "via %s: not in range", s->saved[v].name), -1;
        s->note[0] = 0;
        s->seq_to = i;
        s->seq_via = v;
        if (v < 0) {
            s->seq = SEQ_TARGET;
            s->seq_at = now + JOIN_S;
        } else if (s->joined == v) {   /* already on via: straight to the Tailscale wait */
            ts_start(s, now);
            s->seq = SEQ_TS;
            s->seq_at = now + TS_WAIT_S;
        } else {
            s->seq = SEQ_VIA;
            s->seq_at = now + JOIN_S;
        }
        return 0;
    }
    if (!strcmp(b, "forget")) {
        if (s->joined == i) s->joined = -1;
        else if (s->joined > i) s->joined--;
        for (int j = 0; j < s->n_saved; j++)
            if (!strcmp(s->saved[j].via, name)) s->saved[j].via[0] = 0;   /* nothing joins via a forgotten one */
        memmove(&s->saved[i], &s->saved[i + 1], (size_t)(--s->n_saved - i) * sizeof *s->saved);
        return 0;
    }
    if (!strcmp(b, "via") && via[0]) {
        if (!strcmp(via, "-")) via[0] = 0;
        else if (sim_find(s, via) < 0 || !strcmp(via, name)) return snprintf(r, n, "via: another saved network"), -1;
        snprintf(s->saved[i].via, sizeof s->saved[i].via, "%.32s", via);   /* a saved name: <= 32 */
        return 0;
    }
    return snprintf(r, n, "unknown command"), -1;
}

/* ---------------- Ports: the demo's ports (jumpboxd reads the real ones: src/daemon/links.c) ---------------- */
static void port(sim_t *s, int i, int st, const char *sum, const char *const *det)
{
    sim_port_t *p = &s->port[i];
    p->st = st;
    snprintf(p->sum, sizeof p->sum, "%s", sum);
    for (p->n_det = 0; det[p->n_det] && p->n_det < PORT_LINES; p->n_det++)
        snprintf(p->det[p->n_det], sizeof p->det[0], "%s", det[p->n_det]);
}

void sim_ports(sim_t *s, int lite)
{
    port(s, PORT_ETH, LS_UP, "100M full, 192.0.2.40", (const char *const[]){
        "Chip     SR9900A 0fe6:9900", "Hub port 1 (internal)", "Link     100 Mb/s full duplex",
        "eth0     192.0.2.40/24", "MAC      00:0e:c6:00:00:2a", NULL});
    port(s, PORT_USBA, LS_UP, "FTDI FT232R serial -> ttyUSB0", (const char *const[]){
        "Device   FT232R USB UART", "ID       0403:6001 (FTDI)", "Driver   ftdi_sio", "Speed    12 Mb/s (full)",
        "Node     /dev/ttyUSB0", "Hub port 2", NULL});
    port(s, PORT_USBC1, LS_OFF, "host, empty", (const char *const[]){
        "Mode     host (hub port 3)", "Device   none", NULL});
    port(s, PORT_USBC2, LS_UP, "power in 5.1 V, charging", (const char *const[]){
        "Power    in, 5.1 V", "Data     none (host mode: hub on)", "In device mode this port is", "the USB gadget (ADB)",
        NULL});
    port(s, PORT_CONSOLE, LS_UP, "ttyUSB0 on USB-A, last 115200", (const char *const[]){
        "ttyUSB0  FT232R on USB-A", "Last     115200 8N1", "ttyAMA0  Grove/Cap UART: off", "         (Grove is in I2C mode)",
        NULL});
    port(s, PORT_POWER, LS_UP, "USB-C 2 in, charging 82%", (const char *const[]){
        "Input    USB-C 2, 5.1 V", "Battery  82%  3.98 V  +640 mA", "Gauge    BQ27220, charging", "Cap 5V   OUT on",
        "Grove 5V on", "Budget   USB+Grove+Cap < 3 W", "         average on battery", NULL});
    port(s, PORT_GROVE, LS_UP, "I2C, 5V on: 0x44 0x76", (const char *const[]){
        "Mode     I2C (G2 SDA, G3 SCL)", "5V       on (< 500 mA)", "Found    0x44 (SHT4x?)", "         0x76 (BMP280?)",
        "Internal 0x10 codec  0x32 RTC", "         0x34 keys   0x4F IOE", "         0x68 IMU", NULL});
    port(s, PORT_CAP, LS_UP, "LoRa SX1262, 5V OUT on", (const char *const[]){
        "Cap      LoRa SX1262 (SPI CE1)", "5V OUT   on", "Pins 1/3 GPIO (not USB4)", "UART     shared with Grove",
        "Detected by SPI probe", NULL});
    port(s, PORT_HDMI, LS_OFF, "not connected", (const char *const[]){"Status   disconnected", "Max      1080p30", NULL});
    port(s, PORT_AUDIO, LS_OFF, "nothing plugged", (const char *const[]){
        "Jack     empty (G17)", "Mic      CTIA wiring (MIC_SW)", NULL});
    port(s, PORT_CAM, lite ? LS_ABSENT : LS_UP, "IMX219 detected", (const char *const[]){
        "Sensor   Sony IMX219 8 MP", "Bus      CSI, 4 lanes", NULL});
    port(s, PORT_SD, LS_UP, "32 GB, 21.4 GB free", (const char *const[]){
        "Card     32 GB (mmcblk0)", "Root     21.4 GB free", NULL});
}

int sim_port_at(const sim_t *s, int row)
{
    for (int i = 0; i < PORT_COUNT; i++)
        if (s->port[i].st != LS_ABSENT && row-- == 0) return i;
    return -1;
}

int sim_port_rows(const sim_t *s)
{
    int n = 0;
    while (sim_port_at(s, n) >= 0) n++;
    return n;
}
