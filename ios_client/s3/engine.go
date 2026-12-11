// Package s3 запускает Xray-ядро с fedarisha-аутбаундом внутри iOS
// Network Extension. sing-box (Libbox) не знает тип `s3bypass`, поэтому
// профиль отправляет трафик на loopback SOCKS, а это ядро поднимает
// inbound `socks` и outbound `fedarisha` из конфига X-S3-Config.
package s3

import (
	"errors"
	"strings"
	"sync"

	"github.com/xtls/xray-core/core"
	"github.com/xtls/xray-core/infra/conf/serial"
	_ "github.com/xtls/xray-core/main/distro/all"
)

var (
	mu       sync.Mutex
	instance *core.Instance
	lastErr  string
)

// Start поднимает Xray-инстанс по полному JSON-конфигу.
// Повторный вызов сначала останавливает предыдущий инстанс.
// false — запуск не удался, текст ошибки в LastError.
func Start(configJSON string) bool {
	mu.Lock()
	defer mu.Unlock()

	if strings.TrimSpace(configJSON) == "" {
		lastErr = errors.New("s3: пустой конфиг").Error()
		return false
	}
	stopLocked()

	config, err := serial.LoadJSONConfig(strings.NewReader(configJSON))
	if err != nil {
		lastErr = err.Error()
		return false
	}
	server, err := core.New(config)
	if err != nil {
		lastErr = err.Error()
		return false
	}
	if err = server.Start(); err != nil {
		lastErr = err.Error()
		return false
	}
	instance = server
	lastErr = ""
	return true
}

// Stop гасит Xray-инстанс. Безопасен при повторном вызове.
func Stop() {
	mu.Lock()
	defer mu.Unlock()
	stopLocked()
}

// Running сообщает, поднят ли инстанс.
func Running() bool {
	mu.Lock()
	defer mu.Unlock()
	return instance != nil
}

// LastError возвращает текст последней ошибки запуска.
func LastError() string {
	mu.Lock()
	defer mu.Unlock()
	return lastErr
}

func stopLocked() {
	if instance == nil {
		return
	}
	_ = instance.Close()
	instance = nil
}
