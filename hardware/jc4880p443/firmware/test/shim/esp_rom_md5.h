#pragma once
#include <openssl/md5.h>
typedef MD5_CTX md5_context_t;
#define esp_rom_md5_init(c) MD5_Init(c)
#define esp_rom_md5_update(c, b, n) MD5_Update(c, b, n)
#define esp_rom_md5_final(d, c) MD5_Final(d, c)
