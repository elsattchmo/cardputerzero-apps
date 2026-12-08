/* jumpboxd control protocol: one text line in, one line out ("OK ..." / "ERR <reason>"). */
#ifndef JB_CTL_H
#define JB_CTL_H

#include <stddef.h>

#define CTL_MAX_LINE 512
#define CTL_IMPORT_CHUNK_B64 400   /* 300 raw bytes: "import chunk <base64>" fits one 511-byte line */

typedef enum { CTL_ON, CTL_OFF, CTL_AP, CTL_ROUTING, CTL_STATUS, CTL_SET, CTL_GET,
               CTL_PROFILE_ON, CTL_PROFILE_OFF, CTL_PROFILE_ADD, CTL_PROFILE_DEL, CTL_PROFILES,
               CTL_REACH, CTL_REACH_GET, CTL_EXPORT, CTL_IMPORT_BEGIN, CTL_IMPORT_CHUNK, CTL_IMPORT_COMMIT,
               CTL_WIFI, CTL_WIFI_SCAN, CTL_WIFI_CONNECT, CTL_WIFI_ADD, CTL_WIFI_FORGET, CTL_WIFI_VIA,
               CTL_TS, CTL_TS_UP, CTL_TS_DOWN, CTL_PORTS, CTL_PORT, CTL_GROVE_SCAN,
               CTL_FW_STATUS, CTL_FW_OPEN, CTL_FW_CLOSE, CTL_FW_FTP_TS, CTL_FW_CONFIRM, CTL_FW_UNBAN,
               CTL_FW_ALLOW, CTL_FW_UNALLOW, CTL_FW_SWITCH, CTL_FW_SAFE,
               CTL_LINKLOCAL,
               CTL_INVALID } ctl_verb_t;   /* LINKLOCAL: num 1 on, 0 off, 2 status */   /* CTL_FW_ALLOW: onoff 1 = deny, arg2 the spec; UNALLOW: num the id;
                                              SWITCH: num the switch (fwswitch.h index), onoff; SAFE: num minutes */   /* CTL_INVALID: set on every parse failure */

/* The Wi-Fi, Tailscale and Ports commands take and reply with words (ctl_word): SSIDs may hold spaces.
 *   wifi                      OK <state> <ssid> <signal> <step> <to> <via> <note> [<name> <via> <signal> <age>]...
 *                             state off|connecting|up|failed; signal 0-100, -1 not in range; step idle|via|ts|target|back;
 *                             age: seconds since last used, -1 never
 *   wifi scan                 OK [<ssid> <signal> <secure 0|1>]...   in range, not saved (rescans at most every 20 s)
 *   wifi connect|forget <ssid>, wifi add <ssid> [<psk>], wifi via <ssid> <via>|-
 *   ts                        OK <state> <addr> <tailnet> <login_url> <err> [<name> <online 0|1> <addr>]...   (state Reachable: see README)
 *                             state Running|Starting|NeedsLogin|Stopped|NoState|failed|missing
 *   ts up|down
 *   ports                     OK [<port> <st> <summary>]...   port by jb_port_names, st 0-3 (absent ports left out)
 *   port <name>               OK [<line>]...                  the detail view
 *   grove scan                starts an I2C scan (Grove in I2C mode only); "port grove" shows what answered
 *   linklocal on|off|status   cp0's temporary 169.254.1.250/16 on eth0 (a factory Cambium SM is 169.254.1.1): on adds
 *                             or renews it for 30 min (the kernel's valid_lft drops it after, nothing is saved), off
 *                             removes it. OK <on|off> <secs left>
 *
 * The firewall guard (table inet cp0_guard, guard.h; always loaded, hotspot or not):
 *   fw open ftp <minutes>     FTP (21 + passive 50000-50009) on the gear side and hotspot for 1-240 min, Tailscale too
 *                             when allow-ftp-tailscale is 1; again = a new window. nft element timeouts close it
 *   fw close ftp
 *   fw open usbip|close usbip USB/IP (3240) on the hotspot and Tailscale while sharing (kept alive by jumpboxd, gone
 *                             within 3 min if jumpboxd dies)
 *   fw allow-ftp-tailscale 0|1  jbweb's "Allow FTP over Tailscale" (not kept across a reboot: jbweb sends it again)
 *   fw confirm                keep a new guard the package armed (same as `sudo jumpbox-fw confirm`); ERR nothing to
 *                             confirm when not armed. Without it the guard and the new sshd drop-in revert at the deadline
 *   fw unban <addr>           lift a ban (IPv4 or IPv6, one plain address) and its SSH rate count; OK if it was not banned
 *   fw allow|deny <zone> <tcp|udp> <port|lo-hi> [<addr>|-] [via ...] [try]
 *                             a custom rule, kept in <var>/fw-policy across reboots. OK <id>. A deny can never cover the
 *                             management baseline (keep=) and is refused if it would
 *   fw unallow <id> [via ...] [try]   remove custom rule <id> (allow or deny)
 *   fw <switch> all|off [via ...] [try]   an "allow all" switch (default all, kept across reboots): any id registered
 *                             (fwswitch.h), the built-in or an add-on's; the error for an unknown word lists them
 *   fw cambium all|off [via ...] [try] the "Cambium: allow all" switch (default all, kept across reboots): SNMP replies
 *                             (from UDP 161) and traps (to UDP 162) from Cambium radios, and every radio heard that way
 *     via <zone> <port> <addr>  the caller's own connection (jbweb's requester): with every established SSH session to
 *                             port 22, a change that would no longer admit it is refused ("ERR This would cut off ...")
 *     try                     opt-in auto-undo: the previous policy comes back in 5 min unless `fw confirm`
 *   fw safe <minutes 1-60>    safe mode: SSH and the web on every zone for that long. The Cardputer's screen only (peer
 *                             uid root or pi); logged
 *   fw status                 one line of space-separated key=value; lists are comma separated ("-" empty), fields
 *                             inside an entry '/' separated (IPv6 addresses hold ':'):
 *     guard=0|1               the table is loaded
 *     armed=<secs>            left to confirm a new guard (jbweb shows Confirm while > 0), 0 nothing armed
 *     reverted=0|1            an unconfirmed guard was reverted: held off until `sudo jumpbox-fw arm`
 *     ftp=<secs>              left on the FTP window, 0 closed
 *     ftp_tailscale=0|1 usbip=0|1
 *     zones=<zone>/<if>[+<if>]...           wifi/wlan0,eth/eth0+eth0.*,hotspot/ap0,tailscale/tailscale0,
 *                             bluetooth/pan0+bnep* and other with interface "*" (any interface not listed)
 *     rules=<zone>/<svc>/<proto>/<ports>/<state>/<secs>   the allow matrix in order; state open|closed|limited|timed,
 *                             secs left when timed else 0. Anything not listed is dropped (new connections). ports:
 *                             "22", "50000-50009", or tailscaled's ports joined by '+' ("41641+51136")
 *     drops=<zone>/<packets>  unicast new connections dropped per zone since the guard was loaded (bans included)
 *     bans=<n> banned=<addr>/<secs left>   banned sources, 15 min (over 6 new SSH a minute after a burst of 6), first 8; secs -1 unknown
 *     fails=<addr>/<count>/<port 22|2222>/<age secs>   sshd auth failures per source in the last hour, newest first (8)
 *     events=<age>/<drop|ban>/<zone>/<proto>/<src>/<dport>  the last 8 logged drops (log rate-limited: 10/min/zone)
 *     <id>=0|1 [<tail>]       an add-on's switch registered with status_mid, here; its tail is its own (sources heard)
 *     cambium=0|1 cpeers=<addr>/<secs left>   the Cambium switch and the radios heard (first 8), at the line's end
 *                             with any other switch registered without status_mid
 *     keep=<zone>/<svc>/<proto>/<ports>   the management baseline: always reachable
 *     custom=<id>/<allow|deny>/<zone>/<proto>/<ports>/<addr|->   the custom rules in order
 *     safe=<secs>             left in safe mode, 0 off
 *     blocked=<zone>/<proto>/<src>/<dport>/<count>/<first age>/<last age>   logged drops grouped, most recent first (24) */
typedef struct {
    ctl_verb_t verb;
    char arg1[64];    /* key, profile name or SSID; CTL_REACH: the profile to go via, "" = the uplink;
                         CTL_FW_OPEN/CLOSE: "ftp" or "usbip" */
    char arg2[256];   /* set value, the profiles.conf line of "profile add" (verbatim), CTL_REACH's IPv4 address,
                         CTL_WIFI_ADD's psk ("" open), CTL_WIFI_VIA's via SSID ("" none) */
    int onoff;        /* CTL_AP / CTL_ROUTING: 1 on, 0 off. CTL_REACH: 1 trace, 0 ping. CTL_FW_FTP_TS: 1/0 */
    int num;          /* CTL_REACH_GET: id. CTL_EXPORT: byte offset. CTL_FW_OPEN: minutes (ftp) */
    char data[CTL_IMPORT_CHUNK_B64 + 1];   /* CTL_IMPORT_CHUNK: base64 (charset and length checked) */
    char via[80];     /* CTL_FW_ALLOW/UNALLOW/SWITCH: "<zone> <port> <addr>" or "" */
    int try_;         /* ... with "try" */
} ctl_cmd_t;

/* 0 ok; -1 with a reason in err. A trailing CR/LF is ignored. `fw <id>` takes the ids registered in fwswitch.h */
int ctl_parse(const char *line, ctl_cmd_t *out, char *err, size_t errn);

/* A word: bare (no space or '"') or "double quoted" with \" and \\ inside. 1 with it in w and *p past it and the
 * spaces after; 0 if none is left, it is malformed or it doesn't fit n. */
int ctl_word(const char **p, char *w, size_t n);
/* s as one word: bare when it can be, else quoted. Length, or -1 if it doesn't fit n (out is then ""). */
int ctl_quote(const char *s, char *out, size_t n);

#endif
