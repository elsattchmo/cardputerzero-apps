/* jumpbox screen app: state, the ctl link to jumpboxd (or an in-process dry-run daemon for --demo),
 * keys, and the screen timeout. Drawing is in ui.c. */
#ifndef JB_APP_H
#define JB_APP_H

#include <stddef.h>

#include "../common/ctl.h"
#include "../common/ports.h"
#include "../daemon/jbd.h"
#include "../../../lanprobe/src/lan/config.h"
#include "../common/plugin.h"   /* add-ons: their tabs and Status links */
#include "align.h"              /* the Alignment view (Links: a Cambium SM, through jbweb) */

/* number keys 1-7 jump to these, then 8, 9 to the add-ons' tabs (TAB_COUNT + i); the tab bar shows the numbers.
 * TAB_NONE: a Status link that opens no page */
typedef enum { TAB_NONE = -1, TAB_STATUS = 0, TAB_PORTS, TAB_WIFI, TAB_TS, TAB_JOIN, TAB_VLANS, TAB_SETTINGS, TAB_COUNT } tab_t;
/* Status rows: the links present (ui_links), then these actions, run with Enter */
enum { STAT_POWER, STAT_HOTSPOT, STAT_CALL, STAT_COUNT };
enum { WMENU_CONNECT, WMENU_VIA, WMENU_FORGET, WMENU_BACK, WMENU_COUNT };   /* Wi-Fi: a saved network's menu */
enum { SET_TIMEOUT, SET_IDLE, SET_PASS, SET_BOOT, SET_TS, SET_SSID, SET_WPSK, SET_SUBNET, SET_WEBURL, SET_WEBPW,
       SET_FWSAFE, SET_PIN, SET_LOWPOWER, SET_COUNT };   /* Settings rows; the last two: devctl.c */
#define SET_NUM SET_SSID   /* the rows before it are numbers in set[] */
enum { FORM_NAME, FORM_VLAN, FORM_ADDR, FORM_GW, FORM_DNS, FORM_SAVE, FORM_CANCEL, FORM_COUNT };   /* profile form rows */

#define JB_CTL_PATH "/run/jumpbox/ctl"
#define JBWEB_CTL_PATH "/run/jbweb/ctl"
#define JB_PROFILES_PATH "/etc/jumpbox/profiles.conf"
#define HINT_EACCES "Reboot once so pi joins group jumpbox"
#define HINT_NOSVC "JumpBox service not running (systemctl status jumpboxd)"

typedef struct {
    char name[24], vlan[8], addr[24];   /* vlan "30" or "native"; addr "a.b.c.d/p" or "dhcp" */
    int on;                             /* active */
    int up;                             /* gateway replies: 1, 0, -1 unknown */
} jb_prof_t;

/* the daemon's status line; -1 / "" = unknown (key missing) */
typedef struct {
    int valid;
    int ap, routing, busy, channel, clients, internet;
    char ssid[33], uplink[8], tailscale[8], err[CTL_MAX_LINE];
    jb_prof_t prof[LAN_MAX_PROFILES];   /* active profiles, .up from "up|down" */
    int n_prof;
} jb_status_t;

/* "ap=1 routing=0 ... err=text" (an "OK " prefix is skipped). Unknown keys ignored; err takes the rest of the line. */
void jb_status_parse(const char *line, jb_status_t *s);
/* "name:vlan:addr:state,..." or "-"; state "on"/"up" -> 1. Returns the count (at most max). */
int jb_profiles_parse(const char *list, jb_prof_t *p, int max);
/* WIFI:T:WPA;S:<ssid>;P:<psk>;; with \ ; , : " escaped. -1 if it doesn't fit. */
int jb_qr_payload(const char *ssid, const char *psk, char *out, size_t n);
/* "a.b.c.d/p" -> "http://<first host>:8780"; the stock 10.77.0.1 when the subnet is unknown or malformed */
void jb_web_url(const char *subnet, char *out, size_t n);
/* what to tell the user when connecting to the ctl socket failed with errno err */
const char *jb_conn_hint(int err);

/* Saved Wi-Fi networks, Tailscale and the ports as the screens show them: from jumpboxd ("wifi", "ts", "ports",
 * app_*_parse), or with --demo simulated in-process (sim.c), which takes the same ctl lines ("wifi connect X"). */
#define SIM_MAX 16
typedef struct {
    char name[33], via[33];   /* via "": joins directly; else joins via first, waits for Tailscale, then switches */
    int level;                /* signal bars 0-3, -1 not in range */
    char seen[16];            /* "in range" / "3 d ago" */
    int secure;               /* scan: needs a password */
} sim_net_t;
enum { TS_OFF, TS_STARTING, TS_UP, TS_FAULT, TS_LOGIN };   /* TS_LOGIN: approve ts_url on the phone */
typedef jb_port_t sim_port_t;   /* PORT_* and the port rows: ports.h */
enum { SEQ_IDLE, SEQ_VIA, SEQ_TS, SEQ_TARGET };   /* the connect sequence: join via -> Tailscale up -> join target */
typedef struct {
    sim_net_t saved[SIM_MAX], scan[SIM_MAX];   /* scan: in range, not saved */
    int n_saved, n_scan;
    int joined;                 /* saved[] index, -1 none */
    int w_state;                /* jumpboxd: 0 off, 1 connecting, 2 up, 3 failed (the demo leaves it 0) */
    char w_ssid[33];            /* jumpboxd: the network wlan0 is on or joining */
    int seq, seq_to, seq_via;   /* step, target and via saved[] indexes (-1 none) */
    double seq_at;              /* the step ends (or times out) then */
    char note[80];              /* the last sequence result, "" none */
    int ts, ts_broken;          /* TS_*; ts_broken: never comes up (tests the fallback) */
    double ts_at;
    char ts_addr[16], tailnet[48], ts_url[100], ts_err[80];   /* at least jumpboxd's sizes (links.h) */
    struct { char name[16], addr[16]; int online; } peer[4];
    int n_peer;
    sim_port_t port[PORT_COUNT];
} sim_t;
/* jumpboxd's replies (ctl.h has the formats, an "OK" prefix is skipped) into s; 0 ok, -1 malformed (s keeps what
 * it had where it can) */
int app_wifi_parse(const char *r, sim_t *s);
int app_scan_parse(const char *r, sim_t *s);
int app_ts_parse(const char *r, sim_t *s);
int app_ports_parse(const char *r, sim_t *s);           /* rows; ports not listed are absent */
int app_port_parse(const char *r, sim_port_t *p);       /* one port's detail lines */
void sim_demo(sim_t *s);                    /* the demo's networks, Tailscale up */
void sim_tick(sim_t *s, double now);
/* "wifi connect|add|forget NAME", "wifi via NAME VIA|-", "ts up|down": 0 ok, -1 with the reason in r */
int sim_cmd(sim_t *s, double now, const char *line, char *r, size_t n);
int sim_find(const sim_t *s, const char *name);
void sim_ports(sim_t *s, int lite);          /* the demo's ports; lite: the C155 (no camera) */
int sim_port_at(const sim_t *s, int row);    /* the port shown on that Ports row, -1 past the end */
int sim_port_rows(const sim_t *s);

typedef struct {
    int demo;
    double now;
    tab_t tab;
    int sel;                      /* selected row on VLANs / Settings */

    const char *sock_path;
    const char *web_path;         /* jbweb's ctl socket */
    char subnet[64];              /* jumpboxd's hotspot subnet, "" unknown */
    char web[64];                 /* the web password set from this screen this run; "" unknown (memory only) */
    int fd;                       /* ctl socket, -1 not connected */
    int conn_err;                 /* errno of the last link failure, 0 ok */
    jbd_t *jbd;                   /* --demo: in-process dry-run daemon instead of the socket */
    char demo_dir[64];

    jb_status_t st;
    jb_prof_t prof[LAN_MAX_PROFILES];   /* every profile ("profiles"), .up merged from status */
    int n_prof;
    char psk[64];
    int set[SET_NUM];             /* settings by SET_* (-1 unknown) */
    int del_confirm;              /* VLAN delete asked "Enter again": the next Enter deletes */
    int safe_confirm;             /* Firewall safe mode asked "Enter again": the next Enter opens it */

    struct {                      /* the text editor: takes every key while on */
        int on, max;
        const char *title, *hint;
        char buf[64];
        char cmd[16];             /* save runs "<cmd> <buf>" (e.g. "set ssid"); "" = store into form_f[field] */
        int field;
        int web;                  /* save sends the line to jbweb's socket instead of jumpboxd */
        int spaces, mask;         /* spaces may be typed (SSIDs, passwords); mask: shown as '*' */
    } ed;
    int menu, menu_sel;           /* VLANs / Wi-Fi: the action menu for prof[sel] / sim.saved[sel] */
    int wadd, wadd_sel;           /* Wi-Fi: the add list (networks in range, then "Type a name") */
    char wname[33];               /* Wi-Fi add: the network whose password is being typed */
    sim_t sim;                    /* PROTOTYPE: --demo only */
    int pdet;                     /* Ports: the detail view of the selected row is open */
    int form, form_sel;           /* VLANs: the profile form */
    char form_f[FORM_SAVE][64];   /* field rows by FORM_* */
    char form_extra[64];          /* extra addresses: not editable here, kept as they were */
    char form_old[CTL_MAX_LINE];  /* editing: the profile's line before, its name in form_name; "" = a new one */
    char form_name[24];

    double next_poll, next_settings, next_bat, next_links;

    /* intercom (jbweb): the call screen, and the line-open bar shown on every tab while a call is connected */
    int call_screen;              /* the call screen is up (Calling... / Connected / ended) */
    int call_poll;                /* poll jbweb's call status every second (on the device; tests switch it on) */
    char call_state[16];          /* idle | ringing_user | ringing_site | connected; "" jbweb unreachable */
    int call_secs;
    char call_result[48];         /* why the last call ended, from jbweb ("no answer", ...) */
    int call_vol;                 /* 0-100, Up/Down on the call screen */
    int call_muted;               /* the Cardputer's mic is muted (Enter on the call screen); listening goes on */
    int call_age, call_got, call_heard;   /* the phone link, from jbweb each second: s since heard, % of audio it
                                             got (-1 none sent), frames/s from it; call_age -1 when not connected */
    double next_call_poll;
    double call_ended_at;        /* when the call on screen ended: the screen closes itself 5 s later; 0 live */
    int remote;                   /* REMOTE_* bits: remote use open over jbweb, polled with the call status */
    int bt;                       /* BT_*: cp0's Bluetooth from jbweb's "bt status", polled with the call status */
    int bt_disc;                  /* s left discoverable, 0 not */
    char bt_code[8];              /* a pairing waiting for Y/N: its 6-digit code; "" none */
    char bt_name[25];             /* the pairing device, else the first client ('_' for spaces); "" none */
    int bat_pct, bat_min;         /* -1 unknown */

    char msg[CTL_MAX_LINE];       /* toast */
    double msg_until;

    double last_key;
    int bl_full, bl;              /* full level (the start level if above 20, else 100), level now */
    int bl_broken;                /* a backlight write failed: no dim/off, no swallowed keys */
    align_t align;                /* Links: the Alignment view (align.c) */

    /* device controls (devctl.c): the screen PIN lock, low-power mode, where the power comes from */
    int locked;                   /* the lock screen: only PIN entry and H (hotspot) */
    int pin_known, pin_set, pin_idle;   /* pin_known: jumpboxd's "pin status" heard (locks at start when set) */
    char pin_in[9], pin_old[9];   /* digits typed on the lock screen; the current PIN while changing it */
    int lowpower;                 /* jbweb's low-power mode: backlight held off, a key ends it */
    int bat_src;                  /* PWR_* (power.h) */
    double next_dev;
} app_t;

/* sock_path NULL: JB_CTL_PATH. demo: in-process daemon with demo profiles. 0 ok. */
int  app_init(app_t *a, const char *sock_path, int demo, double now);
void app_tick(app_t *a, double now);   /* polls the daemon, battery, screen timeout */
int  app_key(app_t *a, int kind, char ch);   /* 1 = quit */
void app_shutdown(app_t *a);           /* restores the backlight; the daemon keeps running */

/* remote use of this Cardputer over jbweb: a bar shows on every screen while any is open, and can't be turned off */
#define REMOTE_SHELL 1            /* "shell": a web shell is open */
#define REMOTE_USB 4              /* "usb": a USB device is shared over USB/IP */
#define REMOTE_CONTROL 2          /* "control": someone drives this screen's keys from jbweb's screen mirror */
int app_remote_parse(const char *reply);   /* jbweb's "OK <names>" ("OK -": none) -> REMOTE_* bits */

/* cp0's own Bluetooth (jbweb-btd through jbweb): grey off, blue on, green while a phone or laptop is connected */
enum { BT_ABSENT = -1, BT_OFF, BT_ON, BT_CLIENT };
/* jbweb's "OK <off|on|client> <secs discoverable> <code|-> <name|->" -> a->bt and the bt_* fields; 0 ok, else -1 and
 * BT_ABSENT (jbweb down, or too old to know Bluetooth) */
int app_bt_parse(app_t *a, const char *reply);

/* align.c: the Alignment view. tick polls jbweb (each second, 5 a second while the view is up); key takes every key
 * while the view is up (1 = taken); open shows it (A from any tab) */
void align_tick(app_t *a, double now);
int  align_key(app_t *a, int kind, char ch);
void align_open(app_t *a);
void align_draw(const app_t *a);
/* devctl.c: the PIN lock (jumpboxd keeps the PIN, pin.h), low-power mode (jbweb's "lowpower"), the power source */
void dev_tick(app_t *a, double now);       /* app_tick: polls, idle lock */
int dev_key(app_t *a, int kind, char ch);  /* app_key, first: 1 = the key was taken (lock screen, low-power wake) */
void dev_draw_lock(const app_t *a);        /* ui_draw while locked */
void dev_setting(const app_t *a, int row, char *v, size_t n);   /* SET_PIN / SET_LOWPOWER values */
/* app.c's link helpers for devctl.c: jumpboxd (0 ok, -1 refused with the reason in r, -2 not connected), jbweb */
int app_cmd(app_t *a, const char *line, char *r, size_t n);
int app_web(app_t *a, const char *line, char *buf, size_t n);
void app_toast(app_t *a, const char *m);
void app_hotspot(app_t *a);

/* ui.c */
void ui_draw(const app_t *a);
#define LINK_MAX 8   /* LS_* link states: ports.h */
int ui_links(const app_t *a, tab_t *open);   /* the links present, in Status order, and the tab each opens */
int ui_icon_state(const app_t *a, const char *name);   /* by icon name ("wifi", "ts", "mic"...): LS_* */
extern const char *const tab_names[TAB_COUNT];
int ui_link_register(const jb_link_t *l);   /* an add-on's Status link, after the built-in ones: 0, -1 full */

/* add-ons (plugin.h): app_plugins_load loads them, those in <dir> then <dir>/screen, with the screen app as host
 * (main, at start); their tabs follow the built-in ones */
int app_plugins_load(void);
int app_tab_register(const jb_tab_t *t);    /* its tab number (TAB_COUNT + i), -1 full (9 tabs in all) */
int app_ntabs(void);                        /* built-in + add-on tabs */
const jb_tab_t *app_tab(int tab);           /* an add-on's tab, NULL a built-in one */
const char *app_tab_name(int tab);          /* "STATUS" ... and the add-ons' titles */
extern const char *const set_names[SET_COUNT];

#endif
