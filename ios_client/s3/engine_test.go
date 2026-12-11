package s3

import (
	"strings"
	"testing"

	"github.com/xtls/xray-core/infra/conf/serial"
)

// Конфиг повторяет build_s3_engine_config из app/services/sub_generator.py:
// socks-inbound на loopback + fedarisha-outbound + routing всего трафика.
const testConfig = `{
  "log": {"loglevel": "warning"},
  "inbounds": [
    {
      "tag": "s3-socks",
      "protocol": "socks",
      "listen": "127.0.0.1",
      "port": 19002,
      "settings": {"auth": "noauth", "udp": true}
    }
  ],
  "outbounds": [
    {
      "tag": "s3-bypass",
      "protocol": "fedarisha",
      "settings": {
        "storage": {
          "type": "s3",
          "bucket": "ko-gateway-sync-2026",
          "endpoint": "https://s3.twcstorage.ru",
          "region": "ru-1",
          "accessKey": "ACCESSKEY1234567890",
          "secretKey": "secret-key-for-tests",
          "prefix": "wdtt/main/",
          "sessionsDir": "sessions"
        },
        "tuning": {"pollIntervalMs": 150}
      }
    },
    {"tag": "direct", "protocol": "freedom"},
    {"tag": "block", "protocol": "blackhole"}
  ],
  "routing": {
    "domainStrategy": "AsIs",
    "rules": [
      {"type": "field", "network": "tcp,udp", "outboundTag": "s3-bypass"}
    ]
  }
}`

func TestConfigParses(t *testing.T) {
	config, err := serial.LoadJSONConfig(strings.NewReader(testConfig))
	if err != nil {
		t.Fatalf("LoadJSONConfig: %v", err)
	}
	if len(config.Outbound) != 3 {
		t.Fatalf("outbounds = %d, want 3", len(config.Outbound))
	}
	if len(config.Inbound) != 1 {
		t.Fatalf("inbounds = %d, want 1", len(config.Inbound))
	}
}

func TestStartRejectsEmptyConfig(t *testing.T) {
	if Start("   ") {
		t.Fatal("Start accepted an empty config")
	}
	if Start("") {
		t.Fatal("Start accepted an empty config")
	}
	if Running() {
		t.Fatal("engine is running after a failed start")
	}
	if LastError() == "" {
		t.Fatal("LastError is empty after a failed start")
	}
}
