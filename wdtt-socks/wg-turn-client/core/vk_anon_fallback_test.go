package core

import (
	"context"
	"errors"
	"path/filepath"
	"testing"
)

func TestIsVKAnonDisabled(t *testing.T) {
	yes := []string{
		"VK error_code:9005 Call requires auth: anonymous calls are disabled",
		`{"error_code":960,"error_msg":"anonymous calls are disabled"}`,
		"Call requires auth",
	}
	for _, sample := range yes {
		if !isVKAnonDisabled(errors.New(sample)) {
			t.Fatalf("expected anon-disabled for %q", sample)
		}
	}

	no := []string{
		"error_code:10 Internal server error",
		"Call not found",
		"error_code:951",
		"connection reset",
	}
	for _, sample := range no {
		if isVKAnonDisabled(errors.New(sample)) {
			t.Fatalf("unexpected anon-disabled for %q", sample)
		}
	}
	if isVKAnonDisabled(nil) {
		t.Fatal("nil error must not be anon-disabled")
	}
}

func TestVKAnonFallbackNeedsCookies(t *testing.T) {
	dir := t.TempDir()

	oldCookies := vkCookiesPath
	vkCookiesPath = func() string { return filepath.Join(dir, "secrets", "cookies-vk.json") }
	oldSettings := vkSettingsPath
	vkSettingsPath = func() string { return filepath.Join(dir, "vk-auth.json") }
	defer func() {
		vkCookiesPath = oldCookies
		vkSettingsPath = oldSettings
		resetVKAuthSettings()
	}()
	resetVKAuthSettings()

	anonErr := errors.New("error_code:9005 Call requires auth: anonymous calls are disabled")

	// Cookies не сохранены — фолбэк не применяется, вызывающий идёт старым путём.
	if _, _, _, applied, _ := vkCookieFallback(context.Background(), "", 1, anonErr); applied {
		t.Fatal("fallback must not apply without saved cookies")
	}

	// Тумблер включён — работает отдельная cookie-ветка, фолбэк не дублирует её.
	if err := SetVKUseCookies(true); err != nil {
		t.Fatal(err)
	}
	if _, _, _, applied, _ := vkCookieFallback(context.Background(), "", 1, anonErr); applied {
		t.Fatal("fallback must not apply when cookie mode is on")
	}

	// Посторонняя ошибка не должна переключать на cookies.
	if err := SetVKUseCookies(false); err != nil {
		t.Fatal(err)
	}
	if _, _, _, applied, _ := vkCookieFallback(context.Background(), "", 1, errors.New("error_code:10 Internal server error")); applied {
		t.Fatal("unrelated error must not trigger fallback")
	}
}
