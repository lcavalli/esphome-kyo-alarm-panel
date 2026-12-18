#pragma once

#include <array>
#include <functional>
#include <string>
#include <vector>

#include "esphome/components/uart/uart.h"
#include "esphome/core/component.h"
#include "esphome/core/defines.h"
#include "esphome/core/helpers.h"
#include "esphome/core/optional.h"
#include "esphome/core/time.h"
#ifdef USE_TEXT_SENSOR
#include "esphome/components/text_sensor/text_sensor.h"
#endif
#ifdef USE_TIME
#include "esphome/components/time/real_time_clock.h"
#endif

#include "kyo_passthrough.h"
#include "kyo_protocol.h"

namespace esphome::kyo_alarm {

/// Fields of the panel status an entity can be bound to.
enum class StatusField : uint8_t {
  ONLINE,
  ZONE_ACTIVE,
  ZONE_TAMPER,
  ZONE_BYPASS,
  ZONE_ALARM_MEMORY,
  ZONE_TAMPER_MEMORY,
  PARTITION_ALARM,
  WARNINGS,
  TAMPERS,
};

/// Snapshot of the panel status, built from the real-time and status registers.
struct KyoAlarmStatus {
  bool online{false};
  bool realtime_valid{false};
  bool status_valid{false};
  /// Passthrough mode on: the hub does not poll the panel, see KyoAlarmComponent::set_passthrough()
  bool passthrough{false};

  /// Partitions configured in the panel (bit 0 is partition 1)
  uint8_t partitions{0};

  // Real-time register
  uint32_t zone_active{0};
  uint32_t zone_tamper{0};
  uint8_t partition_alarm{0};
  uint8_t warnings{0};
  uint8_t tampers{0};

  // Status register
  uint8_t armed_total{0};
  uint8_t armed_partial{0};
  uint8_t armed_partial_no_delay{0};
  uint8_t disarmed{0};
  uint32_t zone_bypass{0};
  uint32_t zone_alarm_memory{0};
  uint32_t zone_tamper_memory{0};

  /// Partitions armed in any mode.
  uint8_t armed() const {
    return (this->armed_total | this->armed_partial | this->armed_partial_no_delay) & this->partitions;
  }
  /// Bitmap of `field`, or nothing if it is unknown (not read yet, or communication lost).
  optional<uint32_t> get(StatusField field) const;
};

/// Partitions to arm or disarm with KyoAlarmComponent::control_partitions() (bit 0 is partition 1).
struct KyoPartitionControl {
  uint8_t arm_total{0};
  uint8_t arm_partial{0};
  /// Partial arming with entry delays set to 0
  uint8_t arm_partial_no_delay{0};
  uint8_t disarm{0};

  /// Partitions armed with any type.
  uint8_t arm() const { return this->arm_total | this->arm_partial | this->arm_partial_no_delay; }
};

#ifdef USE_KYO_ALARM_EVENT_LOG
/// An event of the panel event log, passed to the on_event automations.
struct KyoEvent {
  /// Event code, see the BIS-KYO documentation
  uint16_t code{0};
  /// Description in the configured language, e.g. "Bypass Zone"
  const char *description{""};
  /// Partition, zone, code, key or call, 1-based; 0 if the event has none
  uint8_t number{0};
  /// Name of the partition, zone, code or key stored in the panel, empty if it has none or it could not be read
  char name[KYO_NAME_SIZE + 1]{};
  /// Panel time of the event, "YYYY-MM-DD hh:mm"
  char time[17]{};
};
#endif

/// Implemented by entities that register with KyoAlarmComponent to receive status updates.
class KyoAlarmListener {
 public:
  virtual void on_status_update(const KyoAlarmStatus &status) = 0;
  virtual void dump_config() {}
};

class KyoAlarmComponent : public uart::UARTDevice, public PollingComponent {
 public:
  using ResultCallback = std::function<void(bool success)>;

  void setup() override;
  void loop() override;
  void update() override;
  void dump_config() override;
  float get_setup_priority() const override { return setup_priority::DATA; }

  void set_model(const char *model, uint8_t max_zones) {
    this->model_ = model;
    this->max_zones_ = max_zones;
  }
  /// Release of this component the firmware was built from (git tag, branch@commit or commit), set at code generation
  void set_component_version(const char *version) { this->component_version_ = version; }
  void register_listener(KyoAlarmListener *listener) { this->listeners_.push_back(listener); }
#ifdef USE_TEXT_SENSOR
  void set_panel_model_text_sensor(text_sensor::TextSensor *sensor) { this->panel_model_text_sensor_ = sensor; }
  void set_firmware_version_text_sensor(text_sensor::TextSensor *sensor) {
    this->firmware_version_text_sensor_ = sensor;
  }
  void set_partition_status_text_sensor(text_sensor::TextSensor *sensor) {
    this->partition_status_text_sensor_ = sensor;
  }
  void set_component_version_text_sensor(text_sensor::TextSensor *sensor) {
    this->component_version_text_sensor_ = sensor;
  }
#ifdef USE_KYO_ALARM_EVENT_LOG
  void set_last_event_text_sensor(text_sensor::TextSensor *sensor) { this->last_event_text_sensor_ = sensor; }
#endif
#endif
#ifdef USE_KYO_ALARM_EVENT_LOG
  /// Called for each new event of the panel event log, not for those logged before the first status read.
  template<typename F> void add_on_event_callback(F &&callback) {
    this->event_callback_.add(std::forward<F>(callback));
  }
#endif
#ifdef USE_TIME
  void set_time(time::RealTimeClock *time) { this->time_ = time; }
  void set_clock_max_drift(uint32_t max_drift_s) { this->clock_max_drift_ = max_drift_s; }
#endif
#ifdef USE_KYO_ALARM_PASSTHROUGH
  void set_passthrough_port(KyoPassthroughPort *port) { this->passthrough_port_ = port; }
  void set_passthrough_idle_timeout(uint32_t timeout_ms) { this->passthrough_idle_timeout_ = timeout_ms; }
#endif

  const KyoAlarmStatus &get_status() const { return this->status_; }
  uint8_t get_max_zones() const { return this->max_zones_; }

  // Commands. They are queued and executed asynchronously, `callback` (if any) is called from loop().

  /// Check `code` against the user PINs stored in the panel.
  void verify_code(const char *code, std::function<void(bool valid)> &&callback);
  /// Arm and disarm partitions in a single write, partitions not in `control` are left as they are.
  void control_partitions(const KyoPartitionControl &control, ResultCallback &&callback = nullptr);
  /// Bypass (exclude) or restore a zone, `zone` is 0-based.
  void set_zone_bypass(uint8_t zone, bool bypass, ResultCallback &&callback = nullptr);
  /// Reset the alarm and tamper memories of all partitions.
  void reset_memory(ResultCallback &&callback = nullptr);
  /// Set the panel clock.
  void set_datetime(const ESPTime &time, ResultCallback &&callback = nullptr);
#ifdef USE_TIME
  /// Set the panel clock from the time source now, regardless of `clock_max_drift`.
  void sync_clock(ResultCallback &&callback = nullptr);
#endif

  // Raw reads, for diagnostics

  /// Send `request`, a read request header in hex (checksum optional), e.g. "F0 00 00 0B 00".
  /// When `callback` is called, get_raw_reply() and get_raw_error() hold the outcome. Writes and the PIN table are
  /// refused, and only one raw read can be in progress.
  void read_raw(const std::string &request, ResultCallback &&callback);
  /// Reply to the last raw read in hex (data and checksum), empty if none was received.
  const std::string &get_raw_reply() const { return this->raw_reply_; }
  /// Why the last raw read failed, empty if it succeeded.
  const std::string &get_raw_error() const { return this->raw_error_; }

#ifdef USE_KYO_ALARM_PASSTHROUGH
  /// Turn the passthrough mode on or off. When on, the hub stops polling and refuses commands; once the requests in
  /// progress are done, the panel UART is forwarded to the passthrough port, as for a lost communication (status
  /// unknown, panel model and partitions read again afterwards). It turns off by itself after the idle timeout.
  void set_passthrough(bool enable);
#endif

 protected:
#ifdef USE_KYO_ALARM_PASSTHROUGH
  friend class KyoPassthroughPort;
#endif

  enum class Phase : uint8_t {
    READ_PANEL_INFO,
    READ_PARTITIONS,
    POLLING,
  };

  struct Request {
    static const size_t MAX_SIZE = KYO_HEADER_SIZE + KYO_REG_ZONE_BYPASS_SIZE + 1;
    std::array<uint8_t, MAX_SIZE> frame{};
    uint8_t frame_size{0};
    /// Bytes expected after the header echo (data and checksum), 0 for writes
    uint8_t reply_size{0};
    /// Writes always wait the full timeout before completing, reads complete as soon as the reply is in
    uint16_t timeout_ms{0};
    /// Do not log the reply (PINs)
    bool sensitive{false};
    std::function<void(bool success, const uint8_t *data)> callback;
  };

  static const size_t QUEUE_SIZE = 8;

  Request make_read_(uint16_t address, uint8_t size, std::function<void(bool, const uint8_t *)> &&callback);
  void enqueue_write_(uint16_t address, const uint8_t *data, uint8_t size, uint16_t timeout_ms,
                      ResultCallback &&callback);
  bool push_back_(Request &&request);
  bool push_front_(Request &&request);
  void start_request_();
  void complete_request_(bool success);

  void handle_panel_info_(const uint8_t *data);
  void handle_partitions_(const uint8_t *data);
  void handle_realtime_(const uint8_t *data);
  void handle_status_(const uint8_t *data);
#ifdef USE_TEXT_SENSOR
  void publish_partition_status_(const uint8_t *data);
#endif
#ifdef USE_KYO_ALARM_EVENT_LOG
  void handle_event_next_(uint8_t next);
  void read_events_(uint8_t first, uint8_t count, bool silent);
  void process_events_();
  void publish_event_();
#endif
  void set_online_(bool online);
#ifdef USE_KYO_ALARM_PASSTHROUGH
  void start_passthrough_();
  void stop_passthrough_();
  void loop_passthrough_();
  void passthrough_write_(const uint8_t *data, size_t len);
  bool passthrough_read_(uint8_t *data, size_t len);
  void log_traffic_(bool to_panel, const uint8_t *data, size_t len);
  void flush_traffic_log_();
#endif
#ifdef USE_TIME
  void on_time_sync_();
  void handle_datetime_(const uint8_t *data);
#endif
  void notify_listeners_();

  const char *model_{""};
  const char *component_version_{"unknown"};
  uint8_t max_zones_{KYO_MAX_ZONES};
  std::vector<KyoAlarmListener *> listeners_;
#ifdef USE_TEXT_SENSOR
  text_sensor::TextSensor *panel_model_text_sensor_{nullptr};
  text_sensor::TextSensor *firmware_version_text_sensor_{nullptr};
  text_sensor::TextSensor *partition_status_text_sensor_{nullptr};
  text_sensor::TextSensor *component_version_text_sensor_{nullptr};
#ifdef USE_KYO_ALARM_EVENT_LOG
  text_sensor::TextSensor *last_event_text_sensor_{nullptr};
#endif
#endif
#ifdef USE_TIME
  time::RealTimeClock *time_{nullptr};
  uint32_t clock_max_drift_{0};
#endif

  Phase phase_{Phase::READ_PANEL_INFO};
  KyoAlarmStatus status_{};
  uint8_t failures_{0};
  /// Whether set_online_() has reported the panel online or offline yet
  bool online_reported_{false};

  // Request queue (ring buffer) and the request in progress
  std::array<Request, QUEUE_SIZE> queue_{};
  size_t queue_head_{0};
  size_t queue_count_{0};
  Request active_{};
  bool busy_{false};
  uint32_t sent_at_{0};
  uint32_t completed_at_{0};
  std::array<uint8_t, KYO_MAX_FRAME_SIZE> rx_{};
  size_t rx_size_{0};

  // PIN table, filled while verifying a code and wiped right after
  std::array<uint8_t, KYO_REG_PINS_1_SIZE + KYO_REG_PINS_2_SIZE> pins_{};

#ifdef USE_KYO_ALARM_EVENT_LOG
  static const uint8_t EVENTS_PER_READ = KYO_MAX_READ_SIZE / KYO_EVENT_SIZE;

  LazyCallbackManager<void(const KyoEvent &)> event_callback_;
  /// Next slot of the event log to read, unknown until the first status read
  optional<uint8_t> event_next_{};
  /// Records read and not processed yet, the event being processed
  bool events_busy_{false};
  bool events_silent_{false};
  uint8_t events_count_{0};
  uint8_t events_index_{0};
  std::array<uint8_t, EVENTS_PER_READ * KYO_EVENT_SIZE> events_{};
  KyoEvent event_{};
#endif

#ifdef USE_KYO_ALARM_PASSTHROUGH
  KyoPassthroughPort *passthrough_port_{nullptr};
  uint32_t passthrough_idle_timeout_{0};
  /// The panel UART is forwarded to the passthrough port
  bool passthrough_active_{false};
  /// Time of the last byte forwarded, either way
  uint32_t passthrough_traffic_at_{0};
  // Bytes forwarded and not logged yet, all in the same direction
  std::array<uint8_t, KYO_MAX_FRAME_SIZE> traffic_{};
  size_t traffic_size_{0};
  bool traffic_to_panel_{false};
#endif

  // Outcome of the last raw read
  bool raw_pending_{false};
  std::string raw_reply_;
  std::string raw_error_;
};

}  // namespace esphome::kyo_alarm
