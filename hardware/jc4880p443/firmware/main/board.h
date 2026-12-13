/* GUITION JC4880P443C_I_W pin map. Source: community notes checked against Guition's
 * JP4880P443_V1.0 schematic (see ../README.md). Not yet verified on our board: confirm
 * anything marked (?) during bring-up. */
#pragma once

#define PANEL_W            480     /* physical, portrait */
#define PANEL_H            800
#define PIN_LCD_RST        5
#define PIN_LCD_BL         23      /* MP3202 boost enable, PWM dimming */
#define DSI_LANES          2
#define DSI_LANE_MBPS      500   /* Guition's rate; 750 gave a garbled panel */
#define DSI_PHY_LDO_CHAN   3
#define DSI_PHY_LDO_MV     2500
/* 60 Hz target: (480+12+42+42) x (800+2+8+166) px x 60 = 33.7 MHz. Our source quotes 28 MHz (~50 Hz).
 * (?) If the panel flickers or rolls at bring-up, drop back to 28. Porches are guesses too. */
#define DPI_CLK_MHZ        34
#define DPI_HSYNC_PW 12
#define DPI_HBP      42
#define DPI_HFP      42
#define DPI_VSYNC_PW 2
#define DPI_VBP      8
#define DPI_VFP      166

#define PIN_I2C_SDA        7
#define PIN_I2C_SCL        8
#define PIN_TP_INT         21
#define PIN_TP_RST         22

#define PIN_AMP_EN         11      /* speaker amp, active high: kept off */
#define PIN_BAT_ADC        53      /* ADC2 channel 4, divider 68k/100k */
#define BAT_DIVIDER_X1000  1680
#define PIN_BOOT_BTN       35
#define PIN_C6_RESET       54      /* owned by esp_hosted once Wi-Fi starts */
