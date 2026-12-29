#ifndef GEONEX_C4_PERSISTENT_KEY_H
#define GEONEX_C4_PERSISTENT_KEY_H

#include "c4_identity.h"

/* A public description, NOT a bound identity or permission to send telemetry.
 * Never persist a c4_bound_identity or treat a PSA ID as proof of ownership. */
typedef struct {
    psa_key_id_t key;
    uint8_t public_point[C4_P256_PUBLIC_POINT_LEN];
} c4_persistent_key;

/* Use an application-reserved PSA user key ID, stable across resets.
 * Caller serializes all key lifecycle operations and supplies a trusted,
 * initialized storage backend. storage_ready is an integration assertion,
 * not an attestation of encryption or physical security.
 * No missing-key, corruption or I/O error causes implicit generation.
 * On all failure paths, *out is zeroed if non-NULL. */
psa_status_t c4_persistent_key_open(psa_key_id_t id, bool storage_ready,
                                    c4_persistent_key *out);

/* Separate, explicit first-provisioning operation. The caller MUST enforce
 * authorization, confirm entropy readiness and own the reserved key ID.
 * Never call this as a recovery action after an open failure.
 * Existing keys are not replaced; PSA rejects duplicate ID creation.
 * If creation succeeded but readback failed, leave the key in place:
 * recover via the authorized provisioning workflow, not by deleting it.
 */
psa_status_t c4_persistent_key_create(psa_key_id_t id, bool storage_ready,
                                      bool authorized, bool entropy_ready,
                                      c4_persistent_key *out);

#endif
