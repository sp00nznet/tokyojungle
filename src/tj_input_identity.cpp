/* See tj_input_identity.h. */
#include "tj_input_identity.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace {

const TjInputIdentity kIdentities[] = {
    {
        "US NPUA80523 v01.00", "NPUA80523",
        "6d253f6429485b43b816fd6884611377626ee95db5dd9200ea58395c93a0812d",
        /* scene_loader_join_lr  */ 0x001F0EBCu,
        /* title_menu_return_lr  */ 0x001F10E8u,
        /* title_gcm_callback_pc */ 0x001F2D3Cu,
        /* save_starter_pc       */ 0x001AC41Cu,
        /* save_worker_pc        */ 0x001ACEB8u,
        "NPUA80523-AUTO-",
    },
    {
        /* Addresses: GENERATION_PROGRESS.md "Source behavioral correction"
         * (EU band translation backed by EU-ELF landmarks). The EU save
         * directory name has not been verified, so the save probe stays
         * refused for this input. */
        "EU NPEA00275 v01.00", "NPEA00275",
        "afd07ed514f7812029e7a12c3c9d843f9f5ddfb008558d7c02bdc3741c4a83f0",
        /* scene_loader_join_lr  */ 0x001F0F8Cu,
        /* title_menu_return_lr  */ 0x001F11B8u,
        /* title_gcm_callback_pc */ 0x001F2E0Cu,
        /* save_starter_pc       */ 0x001AC3FCu,
        /* save_worker_pc        */ 0x001ACE98u,
        nullptr,
    },
};

const TjInputIdentity* g_selected = nullptr;

/* FIPS 180-4 SHA-256. */
struct Sha256 {
    uint32_t h[8] = {0x6a09e667u, 0xbb67ae85u, 0x3c6ef372u, 0xa54ff53au,
                     0x510e527fu, 0x9b05688cu, 0x1f83d9abu, 0x5be0cd19u};
    uint8_t block[64];
    size_t used = 0;
    uint64_t bits = 0;

    static uint32_t rotr(uint32_t x, int n) { return (x >> n) | (x << (32 - n)); }

    void compress(const uint8_t* p)
    {
        static const uint32_t k[64] = {
            0x428a2f98u,0x71374491u,0xb5c0fbcfu,0xe9b5dba5u,0x3956c25bu,0x59f111f1u,0x923f82a4u,0xab1c5ed5u,
            0xd807aa98u,0x12835b01u,0x243185beu,0x550c7dc3u,0x72be5d74u,0x80deb1feu,0x9bdc06a7u,0xc19bf174u,
            0xe49b69c1u,0xefbe4786u,0x0fc19dc6u,0x240ca1ccu,0x2de92c6fu,0x4a7484aau,0x5cb0a9dcu,0x76f988dau,
            0x983e5152u,0xa831c66du,0xb00327c8u,0xbf597fc7u,0xc6e00bf3u,0xd5a79147u,0x06ca6351u,0x14292967u,
            0x27b70a85u,0x2e1b2138u,0x4d2c6dfcu,0x53380d13u,0x650a7354u,0x766a0abbu,0x81c2c92eu,0x92722c85u,
            0xa2bfe8a1u,0xa81a664bu,0xc24b8b70u,0xc76c51a3u,0xd192e819u,0xd6990624u,0xf40e3585u,0x106aa070u,
            0x19a4c116u,0x1e376c08u,0x2748774cu,0x34b0bcb5u,0x391c0cb3u,0x4ed8aa4au,0x5b9cca4fu,0x682e6ff3u,
            0x748f82eeu,0x78a5636fu,0x84c87814u,0x8cc70208u,0x90befffau,0xa4506cebu,0xbef9a3f7u,0xc67178f2u};
        uint32_t w[64];
        for (int i = 0; i < 16; ++i)
            w[i] = (uint32_t)p[4*i] << 24 | (uint32_t)p[4*i+1] << 16 |
                   (uint32_t)p[4*i+2] << 8 | p[4*i+3];
        for (int i = 16; i < 64; ++i) {
            uint32_t s0 = rotr(w[i-15], 7) ^ rotr(w[i-15], 18) ^ (w[i-15] >> 3);
            uint32_t s1 = rotr(w[i-2], 17) ^ rotr(w[i-2], 19) ^ (w[i-2] >> 10);
            w[i] = w[i-16] + s0 + w[i-7] + s1;
        }
        uint32_t a=h[0],b=h[1],c=h[2],d=h[3],e=h[4],f=h[5],g=h[6],hh=h[7];
        for (int i = 0; i < 64; ++i) {
            uint32_t t1 = hh + (rotr(e,6) ^ rotr(e,11) ^ rotr(e,25)) +
                          ((e & f) ^ (~e & g)) + k[i] + w[i];
            uint32_t t2 = (rotr(a,2) ^ rotr(a,13) ^ rotr(a,22)) +
                          ((a & b) ^ (a & c) ^ (b & c));
            hh=g; g=f; f=e; e=d+t1; d=c; c=b; b=a; a=t1+t2;
        }
        h[0]+=a; h[1]+=b; h[2]+=c; h[3]+=d; h[4]+=e; h[5]+=f; h[6]+=g; h[7]+=hh;
    }

    void update(const uint8_t* p, size_t n)
    {
        bits += (uint64_t)n * 8u;
        while (n) {
            size_t take = 64 - used < n ? 64 - used : n;
            memcpy(block + used, p, take);
            used += take; p += take; n -= take;
            if (used == 64) { compress(block); used = 0; }
        }
    }

    void finish(uint8_t out[32])
    {
        const uint64_t total = bits;
        const uint8_t pad = 0x80, zero = 0;
        update(&pad, 1);
        while (used != 56) update(&zero, 1);
        uint8_t len[8];
        for (int i = 0; i < 8; ++i) len[i] = (uint8_t)(total >> (56 - 8*i));
        update(len, 8);
        for (int i = 0; i < 8; ++i)
            for (int j = 0; j < 4; ++j) out[4*i+j] = (uint8_t)(h[i] >> (24 - 8*j));
    }
};

} // namespace

bool tj_sha256_file_hex(const char* path, char out_hex[65])
{
    FILE* f = path ? std::fopen(path, "rb") : nullptr;
    if (!f) return false;
    Sha256 sha;
    uint8_t buf[1 << 16];
    size_t n;
    while ((n = std::fread(buf, 1, sizeof(buf), f)) != 0) sha.update(buf, n);
    const bool ok = !std::ferror(f);
    std::fclose(f);
    if (!ok) return false;
    uint8_t digest[32];
    sha.finish(digest);
    for (int i = 0; i < 32; ++i) std::snprintf(out_hex + 2*i, 3, "%02x", digest[i]);
    return true;
}

const TjInputIdentity* tj_input_identity_select(const char* elf_path)
{
    char hex[65];
    if (!tj_sha256_file_hex(elf_path, hex)) {
        std::fprintf(stderr, "[TJ] input identity: cannot read %s\n",
                     elf_path ? elf_path : "(null)");
        return nullptr;
    }
    for (const TjInputIdentity& id : kIdentities) {
        if (std::strcmp(id.elf_sha256, hex) == 0) {
            g_selected = &id;
            std::printf("[TJ] input identity: %s (sha256 %s)\n", id.name, hex);
            return g_selected;
        }
    }
    std::fprintf(stderr,
                 "[TJ] input identity: unknown ELF sha256 %s; generated code and "
                 "title hooks are input-specific, refusing to boot\n", hex);
    return nullptr;
}

const TjInputIdentity& tj_input_identity(void)
{
    if (!g_selected) {
        std::fputs("[TJ] input identity used before selection\n", stderr);
        std::abort();
    }
    return *g_selected;
}
