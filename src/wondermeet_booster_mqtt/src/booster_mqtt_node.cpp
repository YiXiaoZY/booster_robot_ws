// Booster K1 只读遥测 → 签名 MQTT（WonderMeet）。
// 只订阅状态话题，不创建任何控制 / RPC 请求发布者。
#include <rclcpp/rclcpp.hpp>
#include <booster_interface/msg/battery_state.hpp>
#include <booster_interface/msg/fall_down_state.hpp>
#include <booster_interface/msg/robot_states_msg.hpp>
#include <booster_interface/msg/robot_status_dds_msg.hpp>
#include <mosquitto.h>
#include <nlohmann/json.hpp>
#include <openssl/hmac.h>
#include <arpa/inet.h>
#include <netdb.h>
#include <sys/socket.h>
#include <unistd.h>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <ctime>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <memory>
#include <regex>
#include <sstream>
#include <stdexcept>
#include <string>
using Json = nlohmann::json;
using Clock = std::chrono::steady_clock;
using booster_interface::msg::BatteryState;
using booster_interface::msg::FallDownState;
using booster_interface::msg::RobotStatesMsg;
using booster_interface::msg::RobotStatusDdsMsg;

static constexpr size_t kMaxFaults = 100;

static std::string utc_now() {
  const auto now = std::chrono::system_clock::now();
  const auto seconds = std::chrono::system_clock::to_time_t(now);
  std::tm tm{};
  gmtime_r(&seconds, &tm);
  const auto micros = std::chrono::duration_cast<std::chrono::microseconds>(now.time_since_epoch()).count() % 1000000;
  std::ostringstream s;
  s << std::put_time(&tm, "%Y-%m-%dT%H:%M:%S") << '.' << std::setfill('0') << std::setw(6) << micros << 'Z';
  return s.str();
}

static std::string sign(const std::string &payload, const std::string &secret) {
  unsigned char digest[EVP_MAX_MD_SIZE];
  unsigned int length = 0;
  if (!HMAC(EVP_sha256(), secret.data(), static_cast<int>(secret.size()),
      reinterpret_cast<const unsigned char *>(payload.data()), payload.size(), digest, &length))
    throw std::runtime_error("HMAC signing failed");
  std::ostringstream s;
  for (unsigned int i = 0; i < length; ++i)
    s << std::hex << std::setw(2) << std::setfill('0') << static_cast<unsigned int>(digest[i]);
  return s.str();
}

// 取“连到 Broker 时会用的本机地址”：UDP connect 不发包，只让内核选路由。
static std::string local_ip_towards(const std::string &host, int port) {
  addrinfo hints{}, *result = nullptr;
  hints.ai_family = AF_INET;
  hints.ai_socktype = SOCK_DGRAM;
  if (getaddrinfo(host.c_str(), std::to_string(port).c_str(), &hints, &result) != 0 || !result) return "";
  std::string ip;
  const int fd = socket(AF_INET, SOCK_DGRAM, 0);
  if (fd >= 0) {
    if (connect(fd, result->ai_addr, result->ai_addrlen) == 0) {
      sockaddr_in local{};
      socklen_t size = sizeof(local);
      char text[INET_ADDRSTRLEN] = {};
      if (getsockname(fd, reinterpret_cast<sockaddr *>(&local), &size) == 0 &&
          inet_ntop(AF_INET, &local.sin_addr, text, sizeof(text)))
        ip = text;
    }
    close(fd);
  }
  freeaddrinfo(result);
  return ip == "0.0.0.0" ? "" : ip;
}

// Booster SDK RobotMode：-1 未知 / 0 阻尼 / 1 准备 / 2 行走 / 3 自定义。其余按原始码显示。
static std::string mode_label(int32_t mode) {
  switch (mode) {
    case -1: return "未知模式";
    case 0: return "阻尼";
    case 1: return "准备";
    case 2: return "行走";
    case 3: return "自定义";
    default: return "未识别模式";
  }
}

static double seconds_since(Clock::time_point stamp) {
  return std::chrono::duration<double>(Clock::now() - stamp).count();
}

class BoosterMqttNode : public rclcpp::Node {
 public:
  explicit BoosterMqttNode(const rclcpp::NodeOptions &options) : Node("wondermeet_booster_mqtt", options) {
    number_ = declare_parameter<std::string>("device_number", "K1-001");
    model_ = declare_parameter<std::string>("model", "K1");
    host_ = declare_parameter<std::string>("mqtt_host", "192.168.1.128");
    port_ = declare_parameter<int>("mqtt_port", 1883);
    const auto prefix = declare_parameter<std::string>("topic_prefix", "wondermeet/robot");
    battery_topic_ = declare_parameter<std::string>("battery_topic", "/battery_state");
    states_topic_ = declare_parameter<std::string>("robot_states_topic", "/robot_states");
    fall_topic_ = declare_parameter<std::string>("fall_down_topic", "/fall_down");
    gateway_topic_ = declare_parameter<std::string>("device_gateway_topic", "/device_gateway");
    const double period = declare_parameter<double>("publish_period", 1.0);
    gateway_timeout_ = declare_parameter<double>("gateway_timeout", 3.0);
    battery_timeout_ = declare_parameter<double>("battery_timeout", 10.0);
    fall_timeout_ = declare_parameter<double>("fall_down_timeout", 5.0);
    fixed_source_ip_ = declare_parameter<std::string>("source_ip", "");
    const auto secret_path = declare_parameter<std::string>("token_file", "");
    if (!std::regex_match(number_, std::regex("[A-Za-z0-9_-]{1,32}")) || model_.empty() || host_.empty() ||
        port_ < 1 || port_ > 65535 || prefix.empty() || prefix.back() == '/' ||
        prefix.find_first_of("+#") != std::string::npos || !std::isfinite(period) ||
        period < 0.1 || period > 3.0 || !(gateway_timeout_ > 0) || !(battery_timeout_ > 0) || !(fall_timeout_ > 0))
      throw std::runtime_error("Invalid node parameters (publish_period must be 0.1 to 3 seconds)");

    // Booster 系列专用密钥，与宇树 / 高擎的桥接密钥分开。
    if (const auto value = std::getenv("WONDERMEET_BOOSTER_BRIDGE_TOKEN")) secret_ = value;
    if (secret_.empty()) {
      std::string path = secret_path;
      if (path.empty()) {
        const auto home = std::getenv("HOME");
        path = std::string(home ? home : ".") + "/.config/wondermeet/booster_bridge_token";
      }
      std::ifstream file(path);
      std::getline(file, secret_);
      if (!secret_.empty() && secret_.back() == '\r') secret_.pop_back();
    }
    if (secret_.size() < 32)
      throw std::runtime_error("Missing Booster shared secret: set token_file or WONDERMEET_BOOSTER_BRIDGE_TOKEN (32+ characters)");
    mqtt_topic_ = prefix + "/" + number_ + "/state";

    // K1 的发布端全部是 RELIABLE + TRANSIENT_LOCAL；这样订阅能立刻拿到 /robot_states 这种
    // 只在变化时才发的锁存值，同时与发布端兼容。
    const auto qos = rclcpp::QoS(rclcpp::KeepLast(1)).reliable().transient_local();
    battery_sub_ = create_subscription<BatteryState>(battery_topic_, qos,
      [this](BatteryState::ConstSharedPtr message) { battery_ = std::move(message); battery_received_ = Clock::now(); });
    states_sub_ = create_subscription<RobotStatesMsg>(states_topic_, qos,
      [this](RobotStatesMsg::ConstSharedPtr message) { states_ = std::move(message); });
    fall_sub_ = create_subscription<FallDownState>(fall_topic_, qos,
      [this](FallDownState::ConstSharedPtr message) { fall_ = std::move(message); fall_received_ = Clock::now(); });
    gateway_sub_ = create_subscription<RobotStatusDdsMsg>(gateway_topic_, qos,
      [this](RobotStatusDdsMsg::ConstSharedPtr message) {
        gateway_ = std::move(message);
        gateway_received_ = Clock::now();
        observed_at_ = utc_now();
      });

    mqtt_ = mosquitto_new(("wondermeet-booster-" + number_).c_str(), true, this);
    if (!mqtt_) throw std::runtime_error("Cannot create MQTT client");
    mosquitto_connect_callback_set(mqtt_, [](mosquitto *, void *userdata, int rc) {
      auto *self = static_cast<BoosterMqttNode *>(userdata);
      self->connected_ = rc == 0;
      std::cerr << "MQTT " << (rc == 0 ? "connected" : "connection refused") << " (" << rc << ")\n";
    });
    mosquitto_disconnect_callback_set(mqtt_, [](mosquitto *, void *userdata, int) {
      auto *self = static_cast<BoosterMqttNode *>(userdata);
      self->connected_ = false;
      if (!self->stopping_) std::cerr << "MQTT disconnected; retrying\n";
    });
    mosquitto_reconnect_delay_set(mqtt_, 1, 30, true);
    if (mosquitto_connect_async(mqtt_, host_.c_str(), port_, 30) != MOSQ_ERR_SUCCESS) {
      mosquitto_destroy(mqtt_); mqtt_ = nullptr;
      throw std::runtime_error("MQTT connect initialization failed");
    }
    if (mosquitto_loop_start(mqtt_) != MOSQ_ERR_SUCCESS) {
      mosquitto_destroy(mqtt_); mqtt_ = nullptr;
      throw std::runtime_error("MQTT network loop failed");
    }
    timer_ = create_wall_timer(std::chrono::duration_cast<std::chrono::nanoseconds>(
        std::chrono::duration<double>(period)), [this]() { publish_state(); });
    RCLCPP_INFO(get_logger(), "Read-only %s + %s + %s + %s -> %s:%d/%s", gateway_topic_.c_str(),
      battery_topic_.c_str(), states_topic_.c_str(), fall_topic_.c_str(), host_.c_str(), port_, mqtt_topic_.c_str());
  }

  ~BoosterMqttNode() override {
    stopping_ = true;
    if (timer_) timer_->cancel();
    if (mqtt_) {
      mosquitto_disconnect(mqtt_);
      mosquitto_loop_stop(mqtt_, true);
      mosquitto_destroy(mqtt_);
    }
  }

 private:
  void add_fault(Json &faults, const std::string &code, const std::string &message, bool fault,
                 const std::string &source, int64_t raw = -1) {
    if (fault) has_fault_ = true; else has_warning_ = true;
    if (faults.size() >= kMaxFaults) return;
    Json item = {{"code", code.substr(0, 80)}, {"message", message.substr(0, 300)},
                 {"severity", fault ? "fault" : "warning"}, {"source", source.substr(0, 120)}};
    if (raw >= 0 && raw <= 4294967295LL) item["raw_value"] = raw;
    faults.push_back(item);
  }

  void publish_state() {
    if (!connected_) return;
    if (!gateway_ || seconds_since(gateway_received_) > gateway_timeout_) {
      RCLCPP_WARN_THROTTLE(get_logger(), *get_clock(), 10000, "No fresh %s; publishing paused", gateway_topic_.c_str());
      return;
    }
    if (observed_at_ == last_published_) return;
    has_fault_ = has_warning_ = false;
    Json faults = Json::array();
    const std::string gw = "Booster " + gateway_topic_;

    // 关节：连接、状态码、限位、温度等级；温度取已连接关节的最大值。
    Json temperature = nullptr;
    for (const auto &joint : gateway_->joint_vec) {
      const auto tag = "K1_JOINT_" + std::to_string(joint.index);
      const auto name = "关节 " + joint.name + "（" + std::to_string(joint.index) + "）";
      if (!joint.is_connected) {
        add_fault(faults, tag + "_DISCONNECTED", name + "：未连接", true, gw);
        continue;
      }
      if (joint.status_code != 0)
        add_fault(faults, tag + "_STATUS_" + std::to_string(joint.status_code),
          name + "：状态码 " + std::to_string(joint.status_code), true, gw, joint.status_code);
      if (joint.is_limited != 0)
        add_fault(faults, tag + "_LIMITED", name + "：is_limited=" + std::to_string(joint.is_limited), false, gw, joint.is_limited);
      if (joint.temperature_level > 0)
        add_fault(faults, tag + "_TEMP_LEVEL_" + std::to_string(joint.temperature_level),
          name + "：温度等级 " + std::to_string(joint.temperature_level) + "（" + std::to_string(joint.temperature) + "℃）",
          joint.temperature_level >= 2, gw, joint.temperature_level);
      const auto value = static_cast<double>(joint.temperature);
      if (value >= -50 && value <= 200 && (temperature.is_null() || value > temperature.get<double>())) temperature = value;
    }
    for (const auto &imu : gateway_->imu_vec) {
      const auto tag = "K1_IMU_" + std::to_string(imu.index);
      if (!imu.is_connected) add_fault(faults, tag + "_DISCONNECTED", "IMU " + imu.name + "：未连接", true, gw);
      else if (imu.status_code != 0)
        add_fault(faults, tag + "_STATUS_" + std::to_string(imu.status_code),
          "IMU " + imu.name + "：状态码 " + std::to_string(imu.status_code), true, gw, imu.status_code);
    }
    Json gateway_soc = nullptr;
    for (const auto &battery : gateway_->battery_vec) {
      if (battery.status_code != 0 || battery.status_level > 0)
        add_fault(faults, "K1_BATTERY_STATUS_" + std::to_string(battery.status_code),
          "电池 " + battery.name + "：状态码 " + std::to_string(battery.status_code) + "，等级 " + std::to_string(battery.status_level),
          battery.status_level >= 2, gw, battery.status_code);
      if (gateway_soc.is_null() && std::isfinite(battery.soc) && battery.soc >= 0 && battery.soc <= 100)
        gateway_soc = static_cast<double>(battery.soc);
    }

    // 摔倒状态
    const bool fall_fresh = fall_ && seconds_since(fall_received_) <= fall_timeout_;
    if (fall_fresh) {
      switch (fall_->fall_down_state) {
        case FallDownState::IS_FALLING: add_fault(faults, "K1_FALLING", "机器人正在摔倒", false, fall_topic_, fall_->fall_down_state); break;
        case FallDownState::HAS_FALLEN: add_fault(faults, "K1_HAS_FALLEN", "机器人已摔倒", true, fall_topic_, fall_->fall_down_state); break;
        case FallDownState::IS_GETTING_UP: add_fault(faults, "K1_GETTING_UP", "机器人正在起身", false, fall_topic_, fall_->fall_down_state); break;
        default: break;
      }
    }

    // 电池：优先 /battery_state（电压、电流也在这里），超时退回 /device_gateway 的 soc。
    Json battery = nullptr, voltage = nullptr, current = nullptr;
    if (battery_ && seconds_since(battery_received_) <= battery_timeout_) {
      if (std::isfinite(battery_->soc) && battery_->soc >= 0 && battery_->soc <= 100) battery = static_cast<double>(battery_->soc);
      if (std::isfinite(battery_->voltage)) voltage = static_cast<double>(battery_->voltage);
      if (std::isfinite(battery_->current)) current = static_cast<double>(battery_->current);
    }
    if (battery.is_null()) battery = gateway_soc;

    std::string operating = "unknown";
    if (states_) {
      operating = mode_label(states_->current_mode) + "（mode " + std::to_string(states_->current_mode) +
        " / body " + std::to_string(states_->current_body_control) + "）";
    }
    const char *health = has_fault_ ? "fault" : has_warning_ ? "warning" : "normal";
    Json state = {{"observed_at", observed_at_}, {"battery_percent", battery},
      {"battery_voltage", voltage}, {"battery_current", current},
      {"temperature", temperature}, {"temperature_source", "motor_max"},
      {"operating_state", operating}, {"health_status", health}, {"faults", faults},
      {"diagnostic_scope", "Booster K1：/device_gateway 关节/IMU/电池连接与状态码、温度等级，/fall_down 摔倒状态，"
                           "/battery_state 电量电压电流，/robot_states 运行模式；状态码含义以 Booster 官方文档为准。"}};
    Json payload = {{"schema", "wondermeet.booster.v1"}, {"brand", "booster"}, {"model", model_},
      {"device_number", number_}, {"state", state}};
    const auto source_ip = fixed_source_ip_.empty() ? local_ip_towards(host_, port_) : fixed_source_ip_;
    if (!source_ip.empty()) payload["source_ip"] = source_ip;
    const auto body = payload.dump();
    const auto envelope = Json{{"payload", body}, {"signature", sign(body, secret_)}}.dump();
    const int rc = mosquitto_publish(mqtt_, nullptr, mqtt_topic_.c_str(),
      static_cast<int>(envelope.size()), envelope.data(), 1, false);
    if (rc == MOSQ_ERR_SUCCESS) {
      last_published_ = observed_at_;
      RCLCPP_INFO_THROTTLE(get_logger(), *get_clock(), 10000, "Telemetry sent: battery=%s, joint max=%s, health=%s, faults=%zu",
        battery.dump().c_str(), temperature.dump().c_str(), health, faults.size());
    } else {
      RCLCPP_WARN_THROTTLE(get_logger(), *get_clock(), 10000, "MQTT publish failed (%d)", rc);
    }
  }

  mosquitto *mqtt_{nullptr};
  std::atomic<bool> connected_{false}, stopping_{false};
  bool has_fault_{false}, has_warning_{false};
  std::string secret_, number_, model_, host_, mqtt_topic_, battery_topic_, states_topic_, fall_topic_,
    gateway_topic_, fixed_source_ip_, observed_at_, last_published_;
  int port_{1883};
  double gateway_timeout_{3.0}, battery_timeout_{10.0}, fall_timeout_{5.0};
  Clock::time_point battery_received_{}, fall_received_{}, gateway_received_{};
  BatteryState::ConstSharedPtr battery_;
  RobotStatesMsg::ConstSharedPtr states_;
  FallDownState::ConstSharedPtr fall_;
  RobotStatusDdsMsg::ConstSharedPtr gateway_;
  rclcpp::Subscription<BatteryState>::SharedPtr battery_sub_;
  rclcpp::Subscription<RobotStatesMsg>::SharedPtr states_sub_;
  rclcpp::Subscription<FallDownState>::SharedPtr fall_sub_;
  rclcpp::Subscription<RobotStatusDdsMsg>::SharedPtr gateway_sub_;
  rclcpp::TimerBase::SharedPtr timer_;
};

int main(int argc, char **argv) {
  rclcpp::init(argc, argv);
  if (mosquitto_lib_init() != MOSQ_ERR_SUCCESS) return 1;
  int result = 0;
  try {
    rclcpp::NodeOptions options;
    options.enable_rosout(false).start_parameter_services(false).start_parameter_event_publisher(false);
    auto node = std::make_shared<BoosterMqttNode>(options);
    rclcpp::spin(node);
    node.reset();
  } catch (const std::exception &error) {
    if (rclcpp::ok()) { std::cerr << error.what() << '\n'; result = 1; }
  }
  if (rclcpp::ok()) rclcpp::shutdown();
  mosquitto_lib_cleanup();
  return result;
}
