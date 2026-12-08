//go:build tools

package wdtt

// Keep gomobile in the module graph so gobind can resolve its bind
// support packages from the target module during `gomobile bind`.
import (
	_ "github.com/sagernet/gomobile/bind"
)
