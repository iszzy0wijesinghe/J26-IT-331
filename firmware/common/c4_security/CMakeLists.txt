# Reusable ESP-IDF component. Host tests keep their existing GCC build.
idf_component_register(
    SRCS
        "src/c4_encoder.c"
        "src/c4_p256_der.c"
        "src/c4_crypto.c"
        "src/c4_identity.c"
        "src/c4_persistent_key.c"
        "src/c4_csr.c"
        "src/c4_certificate_store.c"
        "src/c4_provisioning.c"
        "src/c4_signer.c"
        "src/c4_wire.c"
        "src/c4_signed_wire.c"
        "src/c4_session.c"
        "src/c4_session_wire.c"
        "src/c4_outbox.c"
        "src/c4_outbox_wire.c"
        "src/c4_outbox_persist.c"
        "src/c4_node.c"
        "src/c4_sensor_pipeline.c"
        "src/c4_transport.c"
        "src/c4_receipt.c"
        "src/c4_lora.c"
        "port/esp_idf/c4_esp_idf_port.c"
        "port/esp_idf/c4_esp_idf_certificate_store.c"
        "port/esp_idf/c4_esp_idf_outbox_store.c"
        "port/esp_idf/c4_esp_idf_startup.c"
    INCLUDE_DIRS "include"
    REQUIRES mbedtls nvs_flash
    PRIV_REQUIRES esp_timer
)
target_compile_features(${COMPONENT_LIB} PRIVATE c_std_11)
# Encoder requires ordinary floating-point semantics, including NaN checks.
target_compile_options(${COMPONENT_LIB} PRIVATE -fno-fast-math)
