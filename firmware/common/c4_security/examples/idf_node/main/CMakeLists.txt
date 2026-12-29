idf_component_register(
    SRCS "node_main.c"
    REQUIRES c4_security esp_netif esp_event esp_timer nvs_flash lwip
)
