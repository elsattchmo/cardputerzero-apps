/* The CardputerZero's physical ports, as jumpboxd reports them ("ports", "port <name>") and the Ports tab shows them. */
#ifndef JB_PORTS_H
#define JB_PORTS_H

/* in Ports-tab order; a new one is one entry here, one name in ctl.c, one row in ui.c's port_icons, one reader in
 * links.c and one demo fill in sim.c */
enum { PORT_ETH, PORT_USBA, PORT_USBC1, PORT_USBC2, PORT_CONSOLE, PORT_POWER, PORT_GROVE, PORT_CAP, PORT_HDMI,
       PORT_AUDIO, PORT_CAM, PORT_SD, PORT_COUNT };
extern const char *const jb_port_names[PORT_COUNT];   /* "eth", "usba", ...: the protocol's names (ctl.c) */
int jb_port_find(const char *name);                    /* PORT_*, -1 unknown */

/* link and port states: the icon colour (grey, amber, green, red); ABSENT ones aren't shown at all */
enum { LS_ABSENT = -1, LS_OFF, LS_BUSY, LS_UP, LS_FAULT, LS_READY, LS_LIVE = LS_FAULT };   /* LIVE: a mic, camera, shell or
                                                                                       * control in use; READY: on, nobody on it (blue) */

#define PORT_LINES 8
typedef struct {
    int st;                        /* LS_* (app.h): 0 off, 1 busy, 2 up, 3 fault; -1 absent: the row is hidden */
    char sum[48];                  /* the row: what is on it */
    char det[PORT_LINES][44];      /* the detail view */
    int n_det;
} jb_port_t;

#endif
