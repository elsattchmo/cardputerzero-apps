#pragma once
/* NVS in memory (p4sim starts empty each run): str, u16 and blob values, one table for all namespaces */
#include <stdint.h>
#include <string.h>
#include "esp_err.h"
typedef uint32_t nvs_handle_t;
#define NVS_READONLY 0
#define NVS_READWRITE 1
#define ESP_ERR_NVS_NOT_FOUND 0x1102
#define ESP_ERR_NVS_INVALID_LENGTH 0x110c
struct sim_nvs { char key[16], s[80]; uint16_t u; int used; uint8_t b[1024]; size_t bn; };
__attribute__((weak)) struct sim_nvs sim_nvs_tab[16];
static inline struct sim_nvs *sim_nvs_find(nvs_handle_t h, const char *k, int add)
{
    (void)h;
    struct sim_nvs *fr = NULL;
    for (int i = 0; i < 16; i++) {
        if (sim_nvs_tab[i].used && !strcmp(sim_nvs_tab[i].key, k)) return &sim_nvs_tab[i];
        if (!sim_nvs_tab[i].used && !fr) fr = &sim_nvs_tab[i];
    }
    if (!add || !fr) return NULL;
    memset(fr, 0, sizeof *fr); fr->used = 1; strncpy(fr->key, k, sizeof fr->key - 1);
    return fr;
}
static inline esp_err_t nvs_open(const char *ns, int mode, nvs_handle_t *h) { (void)ns; (void)mode; *h = 1; return ESP_OK; }
static inline void nvs_close(nvs_handle_t h) { (void)h; }
static inline esp_err_t nvs_commit(nvs_handle_t h) { (void)h; return ESP_OK; }
static inline esp_err_t nvs_set_str(nvs_handle_t h, const char *k, const char *v)
{ struct sim_nvs *e = sim_nvs_find(h, k, 1); strncpy(e->s, v, sizeof e->s - 1); return ESP_OK; }
static inline esp_err_t nvs_get_str(nvs_handle_t h, const char *k, char *out, size_t *len)   /* out NULL: the length */
{
    struct sim_nvs *e = sim_nvs_find(h, k, 0);
    if (!e) return ESP_ERR_NVS_NOT_FOUND;
    size_t n = strlen(e->s) + 1;
    if (out && *len < n) return ESP_ERR_NVS_INVALID_LENGTH;
    if (out) memcpy(out, e->s, n);
    *len = n;
    return ESP_OK;
}
static inline esp_err_t nvs_set_u16(nvs_handle_t h, const char *k, uint16_t v) { sim_nvs_find(h, k, 1)->u = v; return ESP_OK; }
static inline esp_err_t nvs_get_u16(nvs_handle_t h, const char *k, uint16_t *v)
{ struct sim_nvs *e = sim_nvs_find(h, k, 0); if (!e) return ESP_ERR_NVS_NOT_FOUND; *v = e->u; return ESP_OK; }
static inline esp_err_t nvs_erase_key(nvs_handle_t h, const char *k)
{ struct sim_nvs *e = sim_nvs_find(h, k, 0); if (!e) return ESP_ERR_NVS_NOT_FOUND; e->used = 0; return ESP_OK; }
static inline esp_err_t nvs_set_blob(nvs_handle_t h, const char *k, const void *v, size_t n)
{ struct sim_nvs *e = sim_nvs_find(h, k, 1); if (n > sizeof e->b) return ESP_ERR_NVS_INVALID_LENGTH; memcpy(e->b, v, n); e->bn = n; return ESP_OK; }
static inline esp_err_t nvs_get_blob(nvs_handle_t h, const char *k, void *out, size_t *len)
{
    struct sim_nvs *e = sim_nvs_find(h, k, 0);
    if (!e) return ESP_ERR_NVS_NOT_FOUND;
    if (out && *len < e->bn) return ESP_ERR_NVS_INVALID_LENGTH;
    if (out) memcpy(out, e->b, e->bn);
    *len = e->bn;
    return ESP_OK;
}
