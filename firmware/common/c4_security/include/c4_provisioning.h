#ifndef GEONEX_C4_PROVISIONING_H
#define GEONEX_C4_PROVISIONING_H

#include "c4_certificate_store.h"
#include "c4_csr.h"
#include "c4_session_wire.h"

typedef enum {
    C4_PROVISION_NEW = 0,
    C4_PROVISION_RESUME
} c4_provision_mode;

typedef enum {
    C4_PROVISION_OK = 0,
    C4_PROVISION_INVALID,
    C4_PROVISION_NOT_AUTHORIZED,
    C4_PROVISION_NOT_READY,
    C4_PROVISION_CERT_PRESENT,
    C4_PROVISION_STORE_FAILED,
    C4_PROVISION_KEY_FAILED,
    C4_PROVISION_CSR_FAILED,
    C4_PROVISION_NOT_PROVISIONED,
    C4_PROVISION_CERT_FAILED,
    C4_PROVISION_SESSION_FAILED,
    C4_PROVISION_ALREADY_ACTIVE
} c4_provision_result;

/* Initialize once with {0} for a genuine new boot. Never copy, rewind or
 * persist this state. All operations and the storage/key lifecycle require
 * a single serialized owner. All buffers and inputs must be nonoverlapping. */
typedef struct {
    c4_bound_identity identity;
    c4_session session;
} c4_provisioned_runtime;

/* Explicit enrollment request, before issuance. Only a definitively absent
 * certificate allows a request. NEW creates a key; RESUME only opens it.
 * The policy pin is unused until completion. CSR output capacity must be
 * at least C4_CSR_MAX_DER_BYTES; scratch at least C4_MAX_CERTIFICATE_DER_BYTES.
 * Caller authorizes enrollment and independently confirms storage/entropy.
 * No fallback from RESUME to NEW, no deletion or replacement.
 * If NEW created a key but CSR generation failed, recover via explicit RESUME.
 * On failure *written=0 (if provided); no CSR bytes are published. */
c4_provision_result c4_provision_request(
    const c4_certificate_store *store, const c4_certificate_policy *policy,
    c4_provision_mode mode, bool authorized, bool entropy_ready,
    uint8_t *scratch, size_t scratch_capacity,
    uint8_t *csr, size_t csr_capacity, size_t *written);

/* Trusted policy including certificate pin must come from an independently
 * authenticated provisioning channel. Authorization/entropy flags are
 * caller assertions, not checks of issuer or secure storage. Successful
 * completion binds an identity and starts exactly one secure boot session.
 * A committed cert survives a failed session start: use restore next.
 * Failure leaves runtime inactive/unbound, except ALREADY_ACTIVE preserves
 * the existing live/exhausted runtime unchanged. Never reset a live session.
 * The gateway remains authoritative for certificate validity/revocation. */
c4_provision_result c4_provision_finish(
    const c4_certificate_store *store, const c4_certificate_policy *policy,
    bool authorized, bool entropy_ready,
    const uint8_t *certificate_der, size_t certificate_len,
    uint8_t *scratch, size_t scratch_capacity, c4_provisioned_runtime *runtime);

/* Normal boot: no enrollment, generation or write. Caller must load trusted
 * policy and confirm entropy/storage. No automatic fallback on any failure. */
c4_provision_result c4_provision_restore(
    const c4_certificate_store *store, const c4_certificate_policy *policy,
    bool entropy_ready, uint8_t *scratch, size_t scratch_capacity,
    c4_provisioned_runtime *runtime);

#endif
