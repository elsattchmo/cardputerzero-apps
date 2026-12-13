#pragma once
/* mbedtls's DES (VNC authentication) over OpenSSL's: p4sim links -lcrypto */
#include <openssl/crypto.h>
#include <openssl/des.h>
#include <string.h>
typedef DES_key_schedule mbedtls_des_context;
static inline void mbedtls_des_init(mbedtls_des_context *c) { memset(c, 0, sizeof *c); }
static inline int mbedtls_des_setkey_enc(mbedtls_des_context *c, const unsigned char key[8])
{ DES_cblock k; memcpy(k, key, 8); DES_set_key_unchecked(&k, c); OPENSSL_cleanse(k, sizeof k); return 0; }
static inline int mbedtls_des_crypt_ecb(mbedtls_des_context *c, const unsigned char in[8], unsigned char out[8])
{ DES_ecb_encrypt((const_DES_cblock *)in, (DES_cblock *)out, c, DES_ENCRYPT); return 0; }
static inline void mbedtls_des_free(mbedtls_des_context *c) { OPENSSL_cleanse(c, sizeof *c); }
