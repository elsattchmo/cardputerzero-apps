/* CardputerZero power: LCD backlight (0-100) and the BQ27220 fuel gauge, via sysfs. */
#ifndef JB_POWER_H
#define JB_POWER_H

/* Prefix for the sysfs paths below ("" on the device); tests point it at a temp dir. */
extern const char *power_root;

#define POWER_BACKLIGHT "/sys/class/backlight/backlight/brightness"   /* 0-100, group video */
#define POWER_BATTERY "/sys/class/power_supply/bq27220-0"

int power_backlight_set(int pct);   /* 0 ok, -1 error */
int power_backlight_get(void);      /* 0-100, -1 error */
/* 0 ok with *pct 0-100; *minutes_left -1 when unknown (charging, or the gauge says "No data available").
 * -1 if the capacity can't be read (both set to -1). */
int power_battery(int *pct, int *minutes_left);

/* Where the power comes from. No line the CPU can read says "plugged in" (the M5IOE1 power pins are the board
 * revision, the power switch and the power latch; the charger's state only drives its LED), so this is the BQ27220's
 * current and status: into the battery = charging; about 0 mA while not discharging = plugged in and full (on battery
 * cp0 draws 300+ mA); out of it = on battery. FULL and BATTERY are inferred ("probably"). jbweb's devctl.py agrees. */
enum { PWR_UNKNOWN, PWR_CHARGING, PWR_FULL, PWR_BATTERY };
int power_source(void);
const char *power_source_text(int src);   /* "Plugged in, charging" / "Plugged in, full (probably)" / ... */

#endif
