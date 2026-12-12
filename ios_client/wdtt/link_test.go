package wdtt

import "testing"

func TestParseLinkColon(t *testing.T) {
	li, err := parseLink("wdtt://10.1.2.3:56000:56001:9000:pw:h1,h2#Москва")
	if err != nil {
		t.Fatalf("parse: %v", err)
	}
	if li.IP != "10.1.2.3" || li.DtlsPort != "56000" || li.RawPort != "56001" {
		t.Fatalf("bad endpoints: %+v", li)
	}
	if li.Password != "pw" || len(li.Hashes) != 2 || li.Hashes[1] != "h2" {
		t.Fatalf("bad auth: %+v", li)
	}
}

func TestParseLinkBase64JSON(t *testing.T) {
	link := "wdtt://eyJpcCI6IjEwLjAuMC41IiwiZHRscyI6IjU2MDAwIiwicGFzcyI6InB3IiwiaGFzaCI6ImgxIn0="
	li, err := parseLink(link)
	if err != nil {
		t.Fatalf("parse: %v", err)
	}
	if li.IP != "10.0.0.5" || li.DtlsPort != "56000" || li.Password != "pw" {
		t.Fatalf("bad json link: %+v", li)
	}
	if len(li.Hashes) != 1 || li.Hashes[0] != "h1" {
		t.Fatalf("bad hashes: %+v", li)
	}
	if li.Obfs != "" || li.Workers != 0 {
		t.Fatalf("defaults must stay empty: %+v", li)
	}
}

func TestParseLinkBase64JSONCarriesObfsAndWorkers(t *testing.T) {
	// {"ip":"10.0.0.5","dtls":"56000","raw":"56001","pass":"pw","hash":"h1","obfs":"video","workers":18}
	link := "wdtt://eyJpcCI6IjEwLjAuMC41IiwiZHRscyI6IjU2MDAwIiwicmF3IjoiNTYwMDEiLCJwYXNzIjoicHciLCJoYXNoIjoiaDEiLCJvYmZzIjoidmlkZW8iLCJ3b3JrZXJzIjoxOH0="
	li, err := parseLink(link)
	if err != nil {
		t.Fatalf("parse: %v", err)
	}
	if li.Obfs != "video" || li.Workers != 18 {
		t.Fatalf("obfs=%q workers=%d", li.Obfs, li.Workers)
	}
	if li.RawPort != "56001" || li.Password != "pw" {
		t.Fatalf("bad endpoints: %+v", li)
	}
}

func TestParseLinkRejectsUnknownObfs(t *testing.T) {
	// {"ip":"10.0.0.5","dtls":"56000","pass":"pw","hash":"h1","obfs":"opus"}
	link := "wdtt://eyJpcCI6IjEwLjAuMC41IiwiZHRscyI6IjU2MDAwIiwicGFzcyI6InB3IiwiaGFzaCI6ImgxIiwib2JmcyI6Im9wdXMifQ=="
	li, err := parseLink(link)
	if err != nil {
		t.Fatalf("parse: %v", err)
	}
	if li.Obfs != "" {
		t.Fatalf("unknown obfs must be dropped, got %q", li.Obfs)
	}
}

func TestParseLinkRejects(t *testing.T) {
	for _, raw := range []string{
		"",
		"vless://x",
		"wdtt://10.0.0.1",
		"wdtt://10.0.0.1:notaport:1:2:pw:h",
	} {
		if _, err := parseLink(raw); err == nil {
			t.Fatalf("expected error for %q", raw)
		}
	}
}

func TestParseRawConf(t *testing.T) {
	ip, mtu := parseRawConf("IP=10.66.0.2/16\nMTU=1360\n")
	if ip != "10.66.0.2" || mtu != 1360 {
		t.Fatalf("ip=%q mtu=%d", ip, mtu)
	}
	if _, mtu := parseRawConf("IP=10.0.0.1/24"); mtu != 1280 {
		t.Fatalf("default mtu=%d", mtu)
	}
}

func TestEncodeUDPFrameDomain(t *testing.T) {
	frame := encodeUDPFrame("example.com:443", []byte("x"))
	if frame[0] != 0 || frame[1] != 0 || frame[2] != 0 {
		t.Fatalf("bad rsv/frag: %v", frame[:3])
	}
	if frame[3] != 3 || int(frame[4]) != len("example.com") {
		t.Fatalf("bad domain header: %v", frame[:5])
	}
	if string(frame[5:16]) != "example.com" {
		t.Fatalf("bad domain: %q", frame[5:16])
	}
	if got := frame[16:18]; got[0] != 0x01 || got[1] != 0xBB {
		t.Fatalf("bad port: %v", got)
	}
	if string(frame[18:]) != "x" {
		t.Fatalf("bad payload: %q", frame[18:])
	}
}

func TestEncodeUDPFrameIPv4(t *testing.T) {
	frame := encodeUDPFrame("1.2.3.4:53", []byte{1, 2})
	if frame[3] != 1 {
		t.Fatalf("atyp=%d", frame[3])
	}
	if frame[4] != 1 || frame[5] != 2 || frame[6] != 3 || frame[7] != 4 {
		t.Fatalf("bad ip: %v", frame[4:8])
	}
	if got := frame[8:10]; got[0] != 0 || got[1] != 53 {
		t.Fatalf("bad port: %v", got)
	}
}

func TestPortOf(t *testing.T) {
	if got := portOf("127.0.0.1:19001"); got != 19001 {
		t.Fatalf("got %d", got)
	}
	if got := portOf("bad"); got != 19000 {
		t.Fatalf("fallback got %d", got)
	}
}
