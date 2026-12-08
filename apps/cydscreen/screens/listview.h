/* A scrolling list of equal rows: positions in pixels of the list area (y 0 = its top). */
#ifndef CYD_LISTVIEW_H
#define CYD_LISTVIEW_H

struct listview { int count, top, sel, row_h, height; }; /* top: pixels scrolled */

void lv_init(struct listview *v, int count, int height, int row_h); /* row_h >= 40 CYD px: 36 fb px with the key bar */
int lv_hit(const struct listview *v, int y);                        /* row index or -1 */
void lv_drag(struct listview *v, int dy);                           /* finger moved dy (down > 0): scrolls, clamped */
void lv_key(struct listview *v, int code);                          /* KEY_UP/KEY_DOWN move sel, keep it visible */

#endif
