#include "power.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

const char *power_root = "";

static int read_int(const char *path, int *v)
{
    char p[256];
    snprintf(p, sizeof p, "%s%s", power_root, path);
    FILE *f = fopen(p, "r");
    if (!f) return -1;
    int ok = fscanf(f, "%d", v) == 1;   /* a read error (ENODATA) gives no number */
    fclose(f);
    return ok ? 0 : -1;
}

int power_backlight_set(int pct)
{
    char p[256];
    snprintf(p, sizeof p, "%s%s", power_root, POWER_BACKLIGHT);
    FILE *f = fopen(p, "w");
    if (!f) return -1;
    fprintf(f, "%d\n", pct < 0 ? 0 : pct > 100 ? 100 : pct);
    return fclose(f) ? -1 : 0;
}

int power_backlight_get(void)
{
    int v;
    return read_int(POWER_BACKLIGHT, &v) ? -1 : v;
}

int power_battery(int *pct, int *minutes_left)
{
    int secs;
    *minutes_left = -1;
    if (read_int(POWER_BATTERY "/capacity", pct) || *pct < 0 || *pct > 100) {
        *pct = -1;
        return -1;
    }
    if (!read_int(POWER_BATTERY "/time_to_empty_now", &secs) && secs > 0 && secs < 65535 * 60)   /* 65535 min: gauge's "n/a" */
        *minutes_left = secs / 60;
    return 0;
}

#define IDLE_UA 40000   /* |current| at or under 40 mA, not discharging: plugged in and full (devctl.py's IDLE_MA) */

int power_source(void)
{
    char p[256], st[24] = "";
    int ua = 0, have_ua = !read_int(POWER_BATTERY "/current_now", &ua);
    snprintf(p, sizeof p, "%s%s", power_root, POWER_BATTERY "/status");
    FILE *f = fopen(p, "r");
    if (f) {
        if (!fgets(st, sizeof st, f)) st[0] = 0;
        st[strcspn(st, "\n")] = 0;
        fclose(f);
    }
    if ((have_ua && ua > IDLE_UA) || !strcmp(st, "Charging")) return PWR_CHARGING;
    if ((!strcmp(st, "Full") || !strcmp(st, "Not charging")) && (!have_ua || abs(ua) <= IDLE_UA)) return PWR_FULL;
    if ((have_ua && ua < -IDLE_UA) || !strcmp(st, "Discharging")) return PWR_BATTERY;
    return PWR_UNKNOWN;
}

const char *power_source_text(int src)
{
    return src == PWR_CHARGING ? "Plugged in, charging" : src == PWR_FULL ? "Plugged in, full (probably)"
         : src == PWR_BATTERY ? "On battery (probably)" : "Power source unknown";
}
