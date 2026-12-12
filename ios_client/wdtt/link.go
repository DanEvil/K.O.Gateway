package wdtt

import (
	"encoding/base64"
	"encoding/json"
	"fmt"
	"strconv"
	"strings"
)

// linkInfo is the parsed `wdtt://` panel link.
//
// Colon form: wdtt://host:dtls:wg:local:password[:hash1,hash2][#name]
// JSON form:  wdtt://<base64url(JSON {ip,dtls,pass,hash,obfs,workers})>
type linkInfo struct {
	IP       string
	DtlsPort string
	RawPort  string
	Password string
	Hashes   []string
	// Obfs is the wire mask ("video" | "audio"); empty means the caller's default.
	Obfs string
	// Workers is the parallel TURN session count; 0 means the caller's default.
	Workers int
}

func parseLink(link string) (linkInfo, error) {
	link = strings.TrimSpace(link)
	if !strings.HasPrefix(link, "wdtt://") {
		return linkInfo{}, fmt.Errorf("need wdtt:// link")
	}
	payload := strings.TrimPrefix(link, "wdtt://")
	if i := strings.IndexByte(payload, '#'); i >= 0 {
		payload = payload[:i]
	}
	parts := strings.Split(payload, ":")
	if len(parts) >= 5 && !strings.Contains(payload, "=") && isDigits(parts[1]) {
		li := linkInfo{IP: parts[0], DtlsPort: parts[1], Password: parts[4]}
		if len(parts) > 2 {
			li.RawPort = parts[2]
		}
		if len(parts) > 5 && parts[5] != "" {
			for _, h := range strings.Split(parts[5], ",") {
				if t := strings.TrimSpace(h); t != "" {
					li.Hashes = append(li.Hashes, t)
				}
			}
		}
		if li.IP == "" || li.DtlsPort == "" || li.Password == "" {
			return linkInfo{}, fmt.Errorf("incomplete colon wdtt link")
		}
		return li, nil
	}
	data, err := base64.StdEncoding.DecodeString(payload)
	if err != nil {
		data, err = base64.RawStdEncoding.DecodeString(payload)
		if err != nil {
			return linkInfo{}, fmt.Errorf("not colon, not base64: %w", err)
		}
	}
	var raw map[string]interface{}
	if err := json.Unmarshal(data, &raw); err != nil {
		return linkInfo{}, fmt.Errorf("bad json link: %w", err)
	}
	first := func(keys ...string) string {
		for _, k := range keys {
			if v, ok := raw[k]; ok {
				if s := strings.TrimSpace(fmt.Sprint(v)); s != "" {
					return s
				}
			}
		}
		return ""
	}
	num := func(keys ...string) string {
		for _, k := range keys {
			if v, ok := raw[k]; ok {
				switch n := v.(type) {
				case float64:
					return strconv.FormatInt(int64(n), 10)
				case json.Number:
					return n.String()
				case string:
					if strings.TrimSpace(n) != "" {
						return strings.TrimSpace(n)
					}
				}
			}
		}
		return ""
	}
	li := linkInfo{
		IP:       first("ip", "add"),
		DtlsPort: num("dtls"),
		RawPort:  num("raw"),
		Password: first("pass", "id"),
	}
	if h := first("hash", "vk_hash"); h != "" {
		for _, x := range strings.Split(h, ",") {
			if t := strings.TrimSpace(x); t != "" {
				li.Hashes = append(li.Hashes, t)
			}
		}
	}
	switch strings.ToLower(first("obfs", "obfs_mode")) {
	case "video", "audio":
		li.Obfs = strings.ToLower(first("obfs", "obfs_mode"))
	}
	if w := num("workers"); w != "" {
		if n, err := strconv.Atoi(w); err == nil {
			li.Workers = n
		}
	}
	if li.IP == "" || li.DtlsPort == "" || li.Password == "" {
		return linkInfo{}, fmt.Errorf("incomplete json wdtt link: ip=%q dtls=%q", li.IP, li.DtlsPort)
	}
	return li, nil
}

func isDigits(s string) bool {
	if s == "" {
		return false
	}
	for _, c := range s {
		if c < '0' || c > '9' {
			return false
		}
	}
	return true
}

// parseRawConf reads the engine's raw_config event:
//
//	IP=10.66.0.2/16
//	MTU=1280
func parseRawConf(conf string) (ip string, mtu int) {
	mtu = 1280
	for _, line := range strings.Split(conf, "\n") {
		line = strings.TrimSpace(line)
		if strings.HasPrefix(line, "IP") {
			if parts := strings.SplitN(line, "=", 2); len(parts) == 2 {
				ip = strings.TrimSpace(parts[1])
				if i := strings.IndexByte(ip, '/'); i >= 0 {
					ip = ip[:i]
				}
			}
		}
		if strings.HasPrefix(line, "MTU") {
			if parts := strings.SplitN(line, "=", 2); len(parts) == 2 {
				if n, e := strconv.Atoi(strings.TrimSpace(parts[1])); e == nil {
					mtu = n
				}
			}
		}
	}
	return
}
