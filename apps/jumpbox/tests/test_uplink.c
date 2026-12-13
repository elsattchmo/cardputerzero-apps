/* Unit tests for the uplink checker's pure parts: priorities, the decision table, idle tracking. */
#include "../src/daemon/uplink.h"

#include <stdio.h>
#include <string.h>

static int failures;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); failures++; } } while (0)

#define DEF "ethernet,wifi,phone-hotspot,phone-bt"
#define B(k) (1u << (k))

static void test_priority(void)
{
    CHECK(uplink_priority(DEF, UL_ETH) == 40);
    CHECK(uplink_priority(DEF, UL_WIFI) == 30);
    CHECK(uplink_priority(DEF, UL_PHONE_HS) == 20);
    CHECK(uplink_priority(DEF, UL_PHONE_BT) == 10);
    CHECK(uplink_priority("phone-bt,wifi", UL_PHONE_BT) == 40);
    CHECK(uplink_priority("phone-bt,wifi", UL_WIFI) == 30);
    CHECK(uplink_priority("phone-bt,wifi", UL_ETH) == -1);
    CHECK(uplink_priority("phone-bt,wifi", UL_PHONE_HS) == -1);
    CHECK(uplink_priority(DEF, 7) == -1);
    CHECK(ul_kind("phone-hotspot") == UL_PHONE_HS && ul_kind("bogus") == -1);
    /* around ethernet's position when it is in the order (eth0 keeps NetworkManager's 100) */
    CHECK(uplink_metric(DEF, UL_ETH) == 100 && uplink_metric(DEF, UL_WIFI) == 110 && uplink_metric(DEF, UL_PHONE_BT) == 130);
    CHECK(uplink_metric("wifi,ethernet", UL_WIFI) == 90 && uplink_metric("wifi,ethernet,phone-bt", UL_PHONE_BT) == 110);
    CHECK(uplink_metric("phone-hotspot,wifi,phone-bt,ethernet", UL_PHONE_HS) == 70);
    CHECK(uplink_metric("phone-bt,wifi", UL_PHONE_BT) == 200 && uplink_metric("phone-bt,wifi", UL_WIFI) == 300);
    CHECK(uplink_metric("phone-bt,wifi", UL_ETH) == 500);
}

static void test_decide(void)
{
    static const struct {
        const char *order; int cur; unsigned in; int idle, preempt, autofind; int act, target;
    } t[] = {
        /* higher in range but busy: stay */
        {DEF, UL_PHONE_HS, B(UL_WIFI) | B(UL_PHONE_HS), 0, 0, 1, UL_STAY, -1},
        /* busy but preempt: switch */
        {DEF, UL_PHONE_HS, B(UL_WIFI) | B(UL_PHONE_HS), 0, 1, 1, UL_SWITCH, UL_WIFI},
        /* idle: switch */
        {DEF, UL_PHONE_HS, B(UL_WIFI) | B(UL_PHONE_HS), 1, 0, 1, UL_SWITCH, UL_WIFI},
        /* autofind off: stay, even idle */
        {DEF, UL_PHONE_HS, B(UL_WIFI), 1, 1, 0, UL_STAY, -1},
        /* same kind: stay */
        {DEF, UL_WIFI, B(UL_WIFI), 1, 0, 1, UL_STAY, -1},
        /* only lower in range: stay */
        {DEF, UL_WIFI, B(UL_PHONE_HS) | B(UL_PHONE_BT), 1, 1, 1, UL_STAY, -1},
        /* no current uplink: the best in range when idle */
        {DEF, -1, B(UL_PHONE_HS) | B(UL_PHONE_BT), 1, 0, 1, UL_SWITCH, UL_PHONE_HS},
        /* no current uplink but busy: stay (a join moves the hotspot's channel); preempt: switch */
        {DEF, -1, B(UL_PHONE_HS) | B(UL_PHONE_BT), 0, 0, 1, UL_STAY, -1},
        {DEF, -1, B(UL_PHONE_HS) | B(UL_PHONE_BT), 0, 1, 1, UL_SWITCH, UL_PHONE_HS},
        /* nothing in range */
        {DEF, -1, 0, 1, 0, 1, UL_STAY, -1},
        /* the order decides: phone-bt over wifi */
        {"phone-bt,wifi", UL_WIFI, B(UL_WIFI) | B(UL_PHONE_BT), 1, 0, 1, UL_SWITCH, UL_PHONE_BT},
        /* a kind not in the order is never a target */
        {"wifi", UL_WIFI, B(UL_ETH) | B(UL_WIFI), 1, 0, 1, UL_STAY, -1},
    };
    for (size_t i = 0; i < sizeof t / sizeof *t; i++) {
        ul_state_t s = {t[i].order, t[i].cur, t[i].in, t[i].idle, t[i].preempt, t[i].autofind, "ssh"};
        ul_action_t a = uplink_decide(&s);
        if (a.action != t[i].act || (a.action == UL_SWITCH && a.target != t[i].target) || !a.reason[0]) {
            printf("FAIL row %zu: action %d target %d reason \"%s\"\n", i, a.action, a.target, a.reason);
            failures++;
        }
    }
    ul_state_t s = {DEF, UL_PHONE_HS, B(UL_WIFI), 0, 0, 1, "ssh"};
    CHECK(!strcmp(uplink_decide(&s).reason, "stayed: ssh in use"));
    s.current = -1, s.busy = "clients";
    CHECK(!strcmp(uplink_decide(&s).reason, "stayed: clients in use"));
}

static void test_idle(void)
{
    ul_busy_t b = {0};
    char w[16];
    CHECK(uplink_idle(&b, 1000, w, sizeof w) == 1 && !w[0]);
    b.ssh = 1;
    CHECK(uplink_idle(&b, 1000, w, sizeof w) == 0 && !strcmp(w, "ssh"));
    b.ssh = 0, b.usbip = 1;
    CHECK(uplink_idle(&b, 1000, w, sizeof w) == 0 && !strcmp(w, "usbip"));
    b.usbip = 0, b.clients = 2;
    CHECK(uplink_idle(&b, 1000, w, sizeof w) == 0 && !strcmp(w, "clients"));
    b.clients = 0;
    const char *const sig[] = {"shell", "screen", "files", "page"};
    for (int i = 0; i < 4; i++) {
        ul_busy_t c = {0};
        CHECK(uplink_busy(&c, sig[i], 30, 1000) == 0);
        CHECK(uplink_idle(&c, 1000, w, sizeof w) == 0 && !strcmp(w, sig[i]));
        CHECK(uplink_idle(&c, 1029, w, sizeof w) == 0);
        CHECK(uplink_idle(&c, 1030, w, sizeof w) == 1);   /* lasts until now + secs */
    }
    CHECK(uplink_busy(&b, "page", 0, 1000) == -1 && uplink_busy(&b, "page", 121, 1000) == -1);
    CHECK(uplink_busy(&b, "ssh", 30, 1000) == -1);
    CHECK(uplink_busy(&b, "files", 10, 1000) == 0 && uplink_busy(&b, "files", 5, 1001) == 0);
    CHECK(uplink_idle(&b, 1007, w, sizeof w) == 0);   /* a shorter later signal never cuts the earlier one */
    CHECK(uplink_idle(&b, 1010, w, sizeof w) == 1);
    b.ssh = 1;   /* the first thing in use is named */
    CHECK(uplink_busy(&b, "page", 60, 1000) == 0 && uplink_idle(&b, 1000, w, sizeof w) == 0 && !strcmp(w, "ssh"));
}

int main(void)
{
    test_priority();
    test_decide();
    test_idle();
    if (failures) { printf("%d failure(s)\n", failures); return 1; }
    printf("test_uplink: all passed\n");
    return 0;
}
