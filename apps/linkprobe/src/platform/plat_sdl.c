/* Desktop simulator backend: SDL2 window showing the 320x170 LCD at 3x. */
#include "plat.h"

#include <SDL2/SDL.h>

#include "../ui/gfx.h"

#define SCALE 3

static SDL_Window *win;
static SDL_Renderer *ren;
static SDL_Texture *tex;
static uint32_t esc_down_at;
static int esc_long_sent;
static int ms_down, ms_x, ms_y, ms_pending;   /* the mouse as touchscreen */

int plat_init(void)
{
    if (SDL_Init(SDL_INIT_VIDEO) != 0)
        return -1;
    win = SDL_CreateWindow("LinkProbe - CardputerZero simulator", SDL_WINDOWPOS_CENTERED,
                           SDL_WINDOWPOS_CENTERED, GFX_W * SCALE, GFX_H * SCALE, 0);
    if (!win)
        return -1;
    ren = SDL_CreateRenderer(win, -1, 0);
    if (!ren)
        return -1;
    tex = SDL_CreateTexture(ren, SDL_PIXELFORMAT_RGB565, SDL_TEXTUREACCESS_STREAMING, GFX_W, GFX_H);
    return tex ? 0 : -1;
}

void plat_present(const uint16_t *fb)
{
    SDL_UpdateTexture(tex, NULL, fb, GFX_W * 2);
    SDL_RenderClear(ren);
    SDL_RenderCopy(ren, tex, NULL, NULL);
    SDL_RenderPresent(ren);
}

int plat_poll_key(key_t_ *k)
{
    SDL_Event e;
    k->kind = KEY_NONE_;
    k->ch = 0;
    /* long-press Esc fires while still held */
    if (esc_down_at && !esc_long_sent && SDL_GetTicks() - esc_down_at >= 800) {
        esc_long_sent = 1;
        k->kind = KEY_QUIT;
        return 1;
    }
    while (SDL_PollEvent(&e)) {
        if ((e.type == SDL_MOUSEBUTTONDOWN || e.type == SDL_MOUSEBUTTONUP) && e.button.button == SDL_BUTTON_LEFT)
            ms_down = e.type == SDL_MOUSEBUTTONDOWN, ms_x = e.button.x / SCALE, ms_y = e.button.y / SCALE, ms_pending = 1;
        else if (e.type == SDL_MOUSEMOTION && ms_down)
            ms_x = e.motion.x / SCALE, ms_y = e.motion.y / SCALE, ms_pending = 1;
        if (e.type == SDL_QUIT) {
            k->kind = KEY_QUIT;
            return 1;
        }
        if (e.type == SDL_KEYUP && e.key.keysym.sym == SDLK_ESCAPE) {
            int was_short = esc_down_at && !esc_long_sent;
            esc_down_at = 0;
            if (was_short) {
                k->kind = KEY_BACK;
                return 1;
            }
            continue;
        }
        if (e.type != SDL_KEYDOWN)
            continue;
        SDL_Keycode s = e.key.keysym.sym;
        if (s == SDLK_ESCAPE) {
            if (!e.key.repeat) {
                esc_down_at = SDL_GetTicks();
                esc_long_sent = 0;
            }
            continue;
        }
        switch (s) {
        case SDLK_TAB: case SDLK_RIGHT: k->kind = KEY_NEXT; return 1;
        case SDLK_LEFT: k->kind = KEY_PREV; return 1;
        case SDLK_UP: k->kind = KEY_UP_; return 1;
        case SDLK_DOWN: k->kind = KEY_DOWN_; return 1;
        case SDLK_RETURN: k->kind = KEY_OK; return 1;
        case SDLK_BACKSPACE: case SDLK_DELETE: k->kind = KEY_BKSP; return 1;
        default:
            if (s >= 32 && s < 127) {
                k->kind = KEY_CHAR;
                k->ch = (char)s;
                return 1;
            }
        }
    }
    return 0;
}

/* shortcut: touch state is only gathered while plat_poll_key drains SDL events, so apps must call it each frame */
int plat_poll_touch(int *down, int *x, int *y)
{
    if (!ms_pending) return 0;
    ms_pending = 0;
    *down = ms_down, *x = ms_x, *y = ms_y;
    return 1;
}
int plat_has_touch(void) { return 1; }

void plat_shutdown(void)
{
    if (tex) SDL_DestroyTexture(tex);
    if (ren) SDL_DestroyRenderer(ren);
    if (win) SDL_DestroyWindow(win);
    SDL_Quit();
}

/* the terminal's raw-key and any-size API: not in the simulator */
int plat_poll_raw(int *code, int *value) { (void)code; (void)value; return 0; }
int plat_input_fds(int *fds, int n) { (void)fds; (void)n; return 0; }
int plat_screen_size(int *w, int *h) { *w = GFX_W, *h = GFX_H; return 0; }
int plat_present_buf(const uint16_t *buf, int w, int h)
{
    if (w != GFX_W || h != GFX_H) return -1;
    plat_present(buf);
    return 0;
}
