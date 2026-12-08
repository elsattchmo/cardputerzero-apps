/* A display-less plat for test_launcher.sh: no screen; $FAKE_KBD_GONE set = the keyboard device is gone, which
 * plat_fbdev reports as 1 with KEY_NONE_ (its read error). */
#include <stdlib.h>

#include "platform/plat.h"

int plat_init(void) { return 0; }
void plat_present(const uint16_t *fb565) { (void)fb565; }
void plat_shutdown(void) {}

int plat_poll_key(key_t_ *k) {
    k->kind = KEY_NONE_;
    k->ch = 0;
    return getenv("FAKE_KBD_GONE") != NULL;
}
