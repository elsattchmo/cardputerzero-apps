/* The guard's on/off switches ("<id>: allow all"): a registry of entries, each with its own matrix rows (kind
 * FW_SWITCH + its index), its policy key and ctl word (its id), and optional hooks that add nft text. Built-in entries
 * register at startup through fw_switch_register(), the same call a run-time add-on uses. */
#ifndef JB_FWSWITCH_H
#define JB_FWSWITCH_H

#include "guard.h"

typedef struct { char *b; size_t n, len; int over; } fw_text_t;   /* a string builder: over = it did not fit */
void fw_put(fw_text_t *o, const char *fmt, ...) __attribute__((format(printf, 2, 3)));

typedef struct fw_switch {
    const char *id;               /* ctl word and policy key: "cambium" ([a-z0-9_], not "next" or "rule") */
    int def_on;                   /* fw_policy_default value */
    const fw_rule_t *rows; int n_rows;   /* rows added to the guard table after each zone's own, kind = this switch */
    void (*nft_sets)(fw_text_t *);              /* optional: extra sets (may be NULL) */
    void (*zone_rules)(fw_text_t *, int zone);  /* optional: extra accept lines in a zone with rows, while on */
    void (*status_tail)(fw_text_t *, const fw_nft_t *nft);   /* optional: text after " <id>=%d" */
    /* the nft text of one of its rows while on (ports: the row's, nft-formatted). NULL: "<proto> dport <ports> accept" */
    void (*row_rule)(fw_text_t *, const fw_rule_t *r, const char *ports);
    void (*nft_parse)(const char *listing, fw_nft_t *o);   /* optional: its part of `nft list table` */
    int status_mid;   /* 1: " <id>=" goes after events= (where the first switch's always was), 0: at the line's end */
    int order;        /* the registry is sorted by it (equal: registration order): the wire order of rows, fw-policy
                         keys and status fields, whichever registers first */
} fw_switch_t;

extern const fw_switch_t *fw_switches[FW_MAX_SWITCHES];
extern int fw_n_switches;
/* 0; -1 full, a duplicate, bad or reserved id (a policy key or fw subcommand), or its rows don't fit. Its value in
 * fw_policy: a "<id>=0|1" line kept in fw_policy.extra (taken out of it), else def_on */
int fw_switch_register(const fw_switch_t *sw);
int fw_switch_find(const char *id);              /* index or -1 */
void fw_rules_build(void);   /* guard.c: fw_rules = the zones' own rows, each zone followed by the switches' rows */

/* the elements of nft set <set> in a listing (addr + secs left), the first FW_SHOW kept, all counted */
void fw_parse_set(const char *listing, const char *set, fw_ban_t *el, int *shown, int *all);

/* learned peers, for a switch's hooks (id = its own): every source its rows admit joins the timed sets <id>4/<id>6
 * (FW_PEER_TTL, refreshed by each packet), and everything from them is admitted on its zones */
void fw_peer_sets(fw_text_t *o, const char *id);     /* nft_sets: the two sets */
void fw_peer_accept(fw_text_t *o, const char *id);   /* zone_rules: "ip saddr @<id>4 accept" and v6 */
/* row_rule: "udp sport <from> ... update @<id>4|6" then "udp dport <ports> ...": replies and unsolicited packets */
void fw_peer_rows(fw_text_t *o, const char *id, const char *from, const char *ports);
void fw_peer_parse(const char *listing, const char *id, fw_nft_t *o);   /* nft_parse: the sets into o's slot for id */
/* status_tail: " <key>=<addr>/<secs>,..." ("-" none) from o's slot for id */
void fw_peer_status(fw_text_t *o, const char *key, const char *id, const fw_nft_t *nft);

#endif
