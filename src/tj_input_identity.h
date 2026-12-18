/* Verified game-input identity for title-side guest-address constants.
 *
 * Hand-written title code (main.cpp, tj_crt_overrides.cpp, dispatch_glue.cpp)
 * compares guest return addresses and OPD words that were measured on the US
 * release. The EU PSN release has identical data/BSS layout but shifted code,
 * so every code address must come from the identity of the ELF that was
 * actually loaded. Values mirror scripts/input_identity.py (generation
 * owner) and docs/linux-port/GENERATION_PROGRESS.md; nothing is extrapolated.
 * An ELF whose SHA-256 is not listed is refused: generated code and hooks are
 * specific to one input.
 *
 * A zero field means "not verified for this input": the dependent
 * diagnostic stays inert and says so; behavioural uses must not be zero. */
#ifndef TJ_INPUT_IDENTITY_H
#define TJ_INPUT_IDENTITY_H

#include <stdint.h>

struct TjInputIdentity {
    const char* name;
    const char* title_id;          /* PARAM.SFO TITLE_ID */
    const char* elf_sha256;        /* lowercase hex of decrypted EBOOT.ELF */
    /* Behavioural: return address after the scene controller's JThread join
     * of loading_thread (releases the movie/loader completion latch). */
    uint32_t scene_loader_join_lr;
    /* Diagnostics (TJ_TITLE_STATE / TJ_TITLE_GATE / save probe). */
    uint32_t title_menu_return_lr;
    uint32_t title_gcm_callback_pc;
    uint32_t save_starter_pc;      /* word at OPD 0x0034C210 */
    uint32_t save_worker_pc;       /* word at OPD 0x0034C248 */
    const char* save_dir_prefix;   /* e.g. "NPUA80523-AUTO-"; NULL = unverified */
};

/* Hash the file at elf_path and select its identity. Returns the identity or
 * NULL (and prints why) for unreadable/unknown inputs. Call once, before any
 * guest code runs. */
const TjInputIdentity* tj_input_identity_select(const char* elf_path);

/* The selected identity; aborts if called before a successful select. */
const TjInputIdentity& tj_input_identity(void);

/* Exposed for the identity self-test. Writes 65 bytes (hex + NUL). */
bool tj_sha256_file_hex(const char* path, char out_hex[65]);

#endif
