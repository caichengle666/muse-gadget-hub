// Bridging header: the Rust bridge (see ios/bridge/musebridge.h).
// C interface of ios/bridge (Rust). Every call blocks and returns a JSON string
// that must be released with mg_free. Call from a background queue.
#pragma once
#include <stdint.h>

void mg_free(char *p);
char *mg_init(const char *directory);
char *mg_pair_begin(void);
char *mg_pair_pin(const char *pin);
char *mg_pair_state(void);
char *mg_set_rp_port(unsigned short port);
char *mg_host_pair_begin(const char *name);
char *mg_host_advert(const char *name);
char *mg_import_pairing(const char *path);
char *mg_connect(void);
char *mg_status(void);
char *mg_disconnect(void);
char *mg_mount_ddi(const char *image, const char *trust_cache, const char *manifest);
char *mg_unmount_ddi(void);
/* iOS/iPadOS 26.4+: the DDI as a cryptex through cryptexd (restore_dir = doronz88 Xcode_iOS_DDI_Cryptex files). */
char *mg_install_ddi_cryptex(const char *restore_dir);
/* What is mounted at /System/Developer now: method cryptex / personalized / none. */
char *mg_ddi_mounted(void);
/* Uninstall the DDI cryptex if one is installed (iOS 27+ goes back to Personalized). */
char *mg_uninstall_ddi_cryptex(void);
char *mg_screenshot(const char *path);
char *mg_tap(uint16_t x, uint16_t y);
char *mg_hid_surfaces(void);
char *mg_hid_config(const char *json);
char *mg_drag(uint16_t x1, uint16_t y1, uint16_t x2, uint16_t y2, uint32_t ms);
char *mg_hold_drag(uint16_t x1, uint16_t y1, uint16_t x2, uint16_t y2, uint32_t move_ms, uint32_t hold_ms, uint32_t end_ms);
char *mg_double_tap(uint16_t x, uint16_t y, uint32_t gap_ms);
char *mg_touch_strokes(const char *json);
char *mg_button(const char *name);
char *mg_type(const char *text);
char *mg_key(const char *name);
char *mg_apps(uint8_t all);
char *mg_processes(void);
char *mg_app_launch(const char *bundle_id, uint8_t restart);
char *mg_app_kill(const char *bundle_id);
char *mg_app_state(const char *bundle_id);
char *mg_app_uninstall(const char *bundle_id);
char *mg_install(const char *path);
char *mg_location_set(double lat, double lon);
char *mg_location_clear(void);
char *mg_syslog(uint32_t seconds, const char *filter, uint32_t max);
char *mg_wda_start(const char *bundle_id, uint16_t port);
char *mg_wda_state(void);
char *mg_wda_stop(void);
char *mg_app_names(void);
char *mg_interface_orientation(void);
char *mg_xct_authorize(uint64_t pid);
/* iOS/iPadOS 27+: authorize exactly as device-tested on iOS 27 (7bf36ac authorize_test). */
char *mg_xct_authorize_modern(uint64_t pid);
char *mg_xct_state(void);
char *mg_xct_release(void);
char *mg_xct_host_start(uint64_t pid, const char *bundle_url, const char *module, uint8_t ctrl_caps, const char *session);
char *mg_xct_host_state(void);
char *mg_xct_relaunch(const char *bundle_id, const char *env_json);
#import "MGXCT.h"
