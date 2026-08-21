idf_component_register(SRC_DIRS "."
                       INCLUDE_DIRS "."
                       PRIV_REQUIRES esp_https_ota app_update esp_http_client
                                     nvs_flash esp_wifi esp_netif esp_event)
