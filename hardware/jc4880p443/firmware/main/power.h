#pragma once
#include <stdint.h>
#include "driver/i2c_master.h"
i2c_master_bus_handle_t power_init(void);   /* GPIO defaults, battery ADC, shared I2C bus */
uint16_t power_battery_mv(void);
uint8_t  power_battery_pct(void);           /* 255 = unknown */
void     power_set_mode(int mode);          /* PANEL_PWR_* */
int      power_mode(void);
void     power_idle_tick(uint32_t idle_ms);  /* auto-dim after inactivity */

/* Backlight, as on the CYD: a 0-255 level from the host (cydproto BACKLIGHT), reached by a fade (no current step on
 * the CardputerZero's small 5 V budget), dim at boot, panel off at 0. With no host linked for a while it dims itself. */
#define POWER_BOOT_BL 96          /* ~38% until the host says otherwise (the CYD's BOOT_BL) */
#define POWER_UNLINKED_BL 24      /* ~10%: no host for POWER_UNLINKED_MS */
#define POWER_UNLINKED_MS 60000
void     power_backlight(uint8_t level);     /* the host's level: fades there */
uint8_t  power_backlight_level(void);
void     power_link_tick(int linked);        /* call ~10x/s: dims after POWER_UNLINKED_MS unlinked, restores on link */
